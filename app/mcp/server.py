"""Authenticated MCP server exposing Ticket Ops capabilities over Streamable HTTP."""
import hashlib
import json
import logging
import uuid
from contextlib import asynccontextmanager
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl, Field
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.agents.classifier import VALID_CATEGORIES
from app.agents.retrieval import InMemoryKnowledgeRetriever
from app.config import Settings, get_settings
from app.database import Base, SessionLocal, engine
from app.mcp.auth import JwksAccessTokenVerifier
from app.mcp.schemas import (
    CreateSupportCaseResponse,
    DiagnosticCheck,
    GetTicketResponse,
    RunDiagnosticsResponse,
    SearchKnowledgeResponse,
    SearchTicketsResponse,
    TicketSummary,
    ToolError,
)
from app.models import (
    SupportCase,
    Ticket,
    TicketApprovalRecord,
    TicketPriority,
    TicketStatus,
    TicketToolAction,
)

logger = logging.getLogger(__name__)

REQUIRED_SCOPES = {
    "mcp:connect",
    "tickets:read",
    "knowledge:read",
    "cases:create",
    "diagnostics:run",
}
TicketCategory = Literal["billing", "technical", "account", "general"]
TicketStatusValue = Literal["open", "in_progress", "escalated", "resolved"]


def _token_provider():
    from mcp.server.auth.middleware.auth_context import get_access_token

    return get_access_token()


def _scope_error(
    principal_provider: Callable[[], AccessToken | None],
    scope: str,
) -> tuple[AccessToken | None, ToolError | None]:
    token = principal_provider()
    if token is None:
        return None, ToolError(
            code="AUTHENTICATION_REQUIRED",
            message="A verified MCP access token is required.",
        )
    if scope not in token.scopes:
        return token, ToolError(
            code="INSUFFICIENT_SCOPE",
            message=f"The caller is not authorized for the required scope: {scope}.",
        )
    return token, None


def _ticket_summary(ticket: Ticket) -> TicketSummary:
    created_at = ticket.created_at.isoformat() if ticket.created_at else ""
    return TicketSummary(
        ticket_id=str(ticket.id),
        title=ticket.title,
        category=ticket.category,
        status=ticket.status.value,
        priority=ticket.priority.value,
        confidence_score=ticket.confidence_score,
        created_at=created_at,
    )


def _validate_ticket_id(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except (TypeError, ValueError, AttributeError):
        return None


def _approval_arguments_hash(tool_name: str, arguments: dict[str, object]) -> str:
    """Canonical hash identical to the hash stored with a graph approval."""
    material = json.dumps(
        {"tool_name": tool_name, "arguments": arguments},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _find_existing_action(
    db,
    *,
    ticket_id: uuid.UUID,
    approval_id: uuid.UUID,
    idempotency_key: str,
    tool_name: str,
    arguments_hash: str,
):
    existing = (
        db.query(TicketToolAction)
        .filter(TicketToolAction.idempotency_key == idempotency_key)
        .one_or_none()
    )
    if existing is None:
        return None, None
    if (
        existing.ticket_id != ticket_id
        or existing.approval_id != approval_id
        or existing.tool_name != tool_name
        or existing.arguments_hash != arguments_hash
    ):
        return existing, ToolError(
            code="IDEMPOTENCY_CONFLICT",
            message="The idempotency key is already bound to a different operation.",
        )
    return existing, None


def _approved_action(
    db,
    *,
    approval_id: uuid.UUID,
    ticket_id: uuid.UUID,
    tool_name: str,
    arguments_hash: str,
):
    approval = db.get(TicketApprovalRecord, approval_id)
    if (
        approval is None
        or approval.ticket_id != ticket_id
        or approval.stage != "tool_execution"
        or approval.tool_name != tool_name
        or approval.approved_payload_hash != arguments_hash
        or approval.approved is not True
    ):
        return None
    if approval.consumed_at is not None:
        return None
    return approval


def _persist_action(
    db,
    *,
    ticket_id: uuid.UUID,
    approval: TicketApprovalRecord,
    idempotency_key: str,
    arguments_hash: str,
    tool_name: str,
    invoked_by: str,
    result: dict,
):
    action = TicketToolAction(
        ticket_id=ticket_id,
        approval_id=approval.id,
        idempotency_key=idempotency_key,
        arguments_hash=arguments_hash,
        tool_name=tool_name,
        invoked_by=invoked_by,
        status="succeeded",
        result=result,
    )
    approval.consumed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(action)
    db.commit()
    db.refresh(action)
    return action


def build_mcp_server(
    settings_override: Settings | None = None,
    principal_provider: Callable[[], AccessToken | None] | None = None,
    token_verifier: TokenVerifier | None = None,
    auth_settings_override: AuthSettings | None = None,
) -> MCPServer:
    """Build an MCP server; production callers must provide OAuth resource-server auth."""
    settings = settings_override or get_settings()
    get_principal = principal_provider or _token_provider

    if auth_settings_override is not None:
        auth_settings = auth_settings_override
        verifier = token_verifier
    elif token_verifier is not None:
        raise ValueError("auth_settings_override is required when injecting a token verifier.")
    else:
        verifier = JwksAccessTokenVerifier(settings)
        issuer = settings.mcp_auth_issuer_url
        resource = settings.mcp_resource_server_url
        if not issuer or not resource:
            raise RuntimeError(
                "MCP_AUTH_ISSUER_URL and MCP_RESOURCE_SERVER_URL must be configured."
            )
        auth_settings = AuthSettings(
            issuer_url=AnyHttpUrl(issuer),
            resource_server_url=AnyHttpUrl(resource),
            required_scopes=["mcp:connect"],
            scopes_supported=sorted(REQUIRED_SCOPES),
            validate_token_resource=True,
        )

    if verifier is None:
        raise ValueError("The MCP HTTP server requires a token verifier.")

    @asynccontextmanager
    async def lifespan(_server):
        Base.metadata.create_all(bind=engine)
        yield

    mcp = MCPServer(
        name="ticket-ops",
        title="Ticket Operations MCP Server",
        description="Authenticated ticket search, knowledge retrieval, approved case creation, and diagnostics.",
        instructions=(
            "Use read tools to inspect tickets and support guidance. Write tools require a persisted "
            "human approval identifier and idempotency key. Do not represent simulated diagnostics as "
            "production infrastructure monitoring."
        ),
        version="1.0.0",
        token_verifier=verifier,
        auth=auth_settings,
        lifespan=lifespan,
    )

    @mcp.tool()
    def search_tickets(
        query: Annotated[str, Field(max_length=300)] = "",
        category: TicketCategory | None = None,
        status: TicketStatusValue | None = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
    ) -> SearchTicketsResponse:
        """Search tickets by text, category, and lifecycle status."""
        _, error = _scope_error(get_principal, "tickets:read")
        if error:
            return SearchTicketsResponse(success=False, error=error)

        if category is not None and category not in VALID_CATEGORIES:
            return SearchTicketsResponse(
                success=False,
                error=ToolError(code="INVALID_CATEGORY", message="Unsupported ticket category."),
            )

        db = SessionLocal()
        try:
            statement = db.query(Ticket)
            if query:
                pattern = f"%{query.strip()}%"
                statement = statement.filter(
                    or_(Ticket.title.ilike(pattern), Ticket.description.ilike(pattern))
                )
            if category:
                statement = statement.filter(Ticket.category == category)
            if status:
                statement = statement.filter(Ticket.status == TicketStatus(status))

            total = statement.count()
            tickets = (
                statement.order_by(Ticket.created_at.desc())
                .limit(limit)
                .all()
            )
            return SearchTicketsResponse(
                success=True,
                total=total,
                tickets=[_ticket_summary(ticket) for ticket in tickets],
            )
        except SQLAlchemyError:
            logger.exception("MCP search_tickets database failure")
            return SearchTicketsResponse(
                success=False,
                error=ToolError(
                    code="TICKET_STORE_UNAVAILABLE",
                    message="Ticket search is temporarily unavailable.",
                    retryable=True,
                ),
            )
        finally:
            db.close()

    @mcp.tool()
    def get_ticket(ticket_id: str) -> GetTicketResponse:
        """Retrieve the non-contact details and current state of one ticket."""
        _, error = _scope_error(get_principal, "tickets:read")
        if error:
            return GetTicketResponse(success=False, error=error)

        parsed_id = _validate_ticket_id(ticket_id)
        if parsed_id is None:
            return GetTicketResponse(
                success=False,
                error=ToolError(code="INVALID_TICKET_ID", message="ticket_id must be a UUID."),
            )

        db = SessionLocal()
        try:
            ticket = db.get(Ticket, parsed_id)
            if ticket is None:
                return GetTicketResponse(
                    success=False,
                    error=ToolError(code="TICKET_NOT_FOUND", message="The requested ticket does not exist."),
                )
            return GetTicketResponse(success=True, ticket=_ticket_summary(ticket))
        except SQLAlchemyError:
            logger.exception("MCP get_ticket database failure")
            return GetTicketResponse(
                success=False,
                error=ToolError(
                    code="TICKET_STORE_UNAVAILABLE",
                    message="Ticket lookup is temporarily unavailable.",
                    retryable=True,
                ),
            )
        finally:
            db.close()

    @mcp.tool()
    def search_knowledge_base(
        query: Annotated[str, Field(min_length=3, max_length=500)],
        category: TicketCategory,
        limit: Annotated[int, Field(ge=1, le=10)] = 3,
    ) -> SearchKnowledgeResponse:
        """Retrieve category-specific support guidance with source identifiers."""
        _, error = _scope_error(get_principal, "knowledge:read")
        if error:
            return SearchKnowledgeResponse(success=False, error=error)

        try:
            documents = InMemoryKnowledgeRetriever().search(query, category, limit)
            return SearchKnowledgeResponse(
                success=True,
                documents=[
                    {
                        "document_id": document.id,
                        "category": document.category,
                        "title": document.title,
                        "content": document.content,
                        "source": document.source,
                    }
                    for document in documents
                ],
            )
        except Exception:
            logger.exception("MCP search_knowledge_base failure")
            return SearchKnowledgeResponse(
                success=False,
                error=ToolError(
                    code="KNOWLEDGE_RETRIEVAL_FAILED",
                    message="Knowledge retrieval is temporarily unavailable.",
                    retryable=True,
                ),
            )

    @mcp.tool()
    def create_support_case(
        ticket_id: str,
        category: TicketCategory,
        summary: Annotated[str, Field(min_length=10, max_length=2000)],
        evidence_ids: Annotated[list[str], Field(max_length=20)],
        approval_id: str,
        idempotency_key: Annotated[str, Field(min_length=8, max_length=160)],
    ) -> CreateSupportCaseResponse:
        """Create an internal support case after a matching human approval."""
        principal, error = _scope_error(get_principal, "cases:create")
        if error:
            return CreateSupportCaseResponse(success=False, error=error)

        parsed_ticket_id = _validate_ticket_id(ticket_id)
        parsed_approval_id = _validate_ticket_id(approval_id)
        if parsed_ticket_id is None or parsed_approval_id is None:
            return CreateSupportCaseResponse(
                success=False,
                error=ToolError(
                    code="INVALID_IDENTIFIER",
                    message="ticket_id and approval_id must be UUID values.",
                ),
            )

        approved_arguments = {
            "ticket_id": ticket_id,
            "category": category,
            "summary": summary,
            "evidence_ids": evidence_ids,
        }
        arguments_hash = _approval_arguments_hash("create_support_case", approved_arguments)

        db = SessionLocal()
        try:
            existing, conflict = _find_existing_action(
                db,
                ticket_id=parsed_ticket_id,
                approval_id=parsed_approval_id,
                idempotency_key=idempotency_key,
                tool_name="create_support_case",
                arguments_hash=arguments_hash,
            )
            if conflict:
                return CreateSupportCaseResponse(success=False, error=conflict)
            if existing:
                result = existing.result
                return CreateSupportCaseResponse(
                    success=True,
                    support_case_id=result["support_case_id"],
                    ticket_id=ticket_id,
                    category=category,
                    status=result["status"],
                    idempotent_replay=True,
                )

            approval = _approved_action(
                db,
                approval_id=parsed_approval_id,
                ticket_id=parsed_ticket_id,
                tool_name="create_support_case",
                arguments_hash=arguments_hash,
            )
            if approval is None:
                return CreateSupportCaseResponse(
                    success=False,
                    error=ToolError(
                        code="APPROVAL_REQUIRED",
                        message="No unused, matching human approval exists for this support-case action.",
                    ),
                )

            ticket = db.get(Ticket, parsed_ticket_id)
            if ticket is None:
                return CreateSupportCaseResponse(
                    success=False,
                    error=ToolError(code="TICKET_NOT_FOUND", message="The requested ticket does not exist."),
                )

            case = SupportCase(
                ticket_id=parsed_ticket_id,
                category=category,
                summary=summary,
                evidence_ids=evidence_ids,
                status="open",
                created_by=principal.client_id,
            )
            db.add(case)
            db.flush()
            result = {
                "support_case_id": str(case.id),
                "status": "created",
            }
            _persist_action(
                db,
                ticket_id=parsed_ticket_id,
                approval=approval,
                idempotency_key=idempotency_key,
                arguments_hash=arguments_hash,
                tool_name="create_support_case",
                invoked_by=principal.client_id,
                result=result,
            )
            return CreateSupportCaseResponse(
                success=True,
                support_case_id=str(case.id),
                ticket_id=ticket_id,
                category=category,
                status="created",
            )
        except IntegrityError:
            db.rollback()
            existing, conflict = _find_existing_action(
                db,
                ticket_id=parsed_ticket_id,
                approval_id=parsed_approval_id,
                idempotency_key=idempotency_key,
                tool_name="create_support_case",
                arguments_hash=arguments_hash,
            )
            if existing and conflict is None:
                return CreateSupportCaseResponse(
                    success=True,
                    support_case_id=existing.result["support_case_id"],
                    ticket_id=ticket_id,
                    category=category,
                    status=existing.result["status"],
                    idempotent_replay=True,
                )
            return CreateSupportCaseResponse(
                success=False,
                error=ToolError(
                    code="IDEMPOTENCY_CONFLICT",
                    message="A concurrent operation used this approval or idempotency key.",
                ),
            )
        except SQLAlchemyError:
            db.rollback()
            logger.exception("MCP create_support_case database failure")
            return CreateSupportCaseResponse(
                success=False,
                error=ToolError(
                    code="CASE_STORE_UNAVAILABLE",
                    message="Support-case creation is temporarily unavailable.",
                    retryable=True,
                ),
            )
        finally:
            db.close()

    @mcp.tool()
    def run_ticket_diagnostics(
        ticket_id: str,
        approval_id: str,
        idempotency_key: Annotated[str, Field(min_length=8, max_length=160)],
    ) -> RunDiagnosticsResponse:
        """Run read-only consistency checks against the ticket record after approval.

        This tool does not inspect production infrastructure, deploy services, or
        query external monitoring systems.
        """
        principal, error = _scope_error(get_principal, "diagnostics:run")
        if error:
            return RunDiagnosticsResponse(success=False, error=error)

        parsed_ticket_id = _validate_ticket_id(ticket_id)
        parsed_approval_id = _validate_ticket_id(approval_id)
        if parsed_ticket_id is None or parsed_approval_id is None:
            return RunDiagnosticsResponse(
                success=False,
                error=ToolError(
                    code="INVALID_IDENTIFIER",
                    message="ticket_id and approval_id must be UUID values.",
                ),
            )

        approved_arguments = {"ticket_id": ticket_id}
        arguments_hash = _approval_arguments_hash("run_ticket_diagnostics", approved_arguments)

        db = SessionLocal()
        try:
            existing, conflict = _find_existing_action(
                db,
                ticket_id=parsed_ticket_id,
                approval_id=parsed_approval_id,
                idempotency_key=idempotency_key,
                tool_name="run_ticket_diagnostics",
                arguments_hash=arguments_hash,
            )
            if conflict:
                return RunDiagnosticsResponse(success=False, error=conflict)
            if existing:
                return RunDiagnosticsResponse(
                    success=True,
                    ticket_id=ticket_id,
                    execution_mode="ticket_record_inspection",
                    checks=[DiagnosticCheck(**check) for check in existing.result["checks"]],
                    idempotent_replay=True,
                )

            approval = _approved_action(
                db,
                approval_id=parsed_approval_id,
                ticket_id=parsed_ticket_id,
                tool_name="run_ticket_diagnostics",
                arguments_hash=arguments_hash,
            )
            if approval is None:
                return RunDiagnosticsResponse(
                    success=False,
                    error=ToolError(
                        code="APPROVAL_REQUIRED",
                        message="No unused, matching human approval exists for this diagnostic action.",
                    ),
                )

            ticket = db.get(Ticket, parsed_ticket_id)
            if ticket is None:
                return RunDiagnosticsResponse(
                    success=False,
                    error=ToolError(code="TICKET_NOT_FOUND", message="The requested ticket does not exist."),
                )

            checks = [
                {
                    "name": "title_present",
                    "passed": bool(ticket.title.strip()),
                    "detail": "Ticket title is present." if ticket.title.strip() else "Ticket title is empty.",
                },
                {
                    "name": "description_present",
                    "passed": bool(ticket.description.strip()),
                    "detail": (
                        "Ticket description is present."
                        if ticket.description.strip()
                        else "Ticket description is empty."
                    ),
                },
                {
                    "name": "category_assigned",
                    "passed": bool(ticket.category),
                    "detail": (
                        f"Category is {ticket.category}."
                        if ticket.category
                        else "Ticket has not been assigned a category."
                    ),
                },
            ]
            result = {"checks": checks}
            _persist_action(
                db,
                ticket_id=parsed_ticket_id,
                approval=approval,
                idempotency_key=idempotency_key,
                arguments_hash=arguments_hash,
                tool_name="run_ticket_diagnostics",
                invoked_by=principal.client_id,
                result=result,
            )
            return RunDiagnosticsResponse(
                success=True,
                ticket_id=ticket_id,
                execution_mode="ticket_record_inspection",
                checks=[DiagnosticCheck(**check) for check in checks],
            )
        except IntegrityError:
            db.rollback()
            existing, conflict = _find_existing_action(
                db,
                ticket_id=parsed_ticket_id,
                approval_id=parsed_approval_id,
                idempotency_key=idempotency_key,
                tool_name="run_ticket_diagnostics",
                arguments_hash=arguments_hash,
            )
            if existing and conflict is None:
                return RunDiagnosticsResponse(
                    success=True,
                    ticket_id=ticket_id,
                    execution_mode="ticket_record_inspection",
                    checks=[DiagnosticCheck(**check) for check in existing.result["checks"]],
                    idempotent_replay=True,
                )
            return RunDiagnosticsResponse(
                success=False,
                error=ToolError(
                    code="IDEMPOTENCY_CONFLICT",
                    message="A concurrent operation used this approval or idempotency key.",
                ),
            )
        except SQLAlchemyError:
            db.rollback()
            logger.exception("MCP run_ticket_diagnostics database failure")
            return RunDiagnosticsResponse(
                success=False,
                error=ToolError(
                    code="DIAGNOSTICS_STORE_UNAVAILABLE",
                    message="Ticket diagnostics are temporarily unavailable.",
                    retryable=True,
                ),
            )
        finally:
            db.close()

    return mcp


def create_asgi_app(settings_override: Settings | None = None):
    """Create the authenticated Streamable HTTP app with explicit Host/Origin checks."""
    settings = settings_override or get_settings()
    server = build_mcp_server(settings_override=settings)
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[
            item.strip()
            for item in settings.mcp_allowed_hosts.split(",")
            if item.strip()
        ],
        allowed_origins=[
            item.strip()
            for item in settings.mcp_allowed_origins.split(",")
            if item.strip()
        ],
    )
    return server.streamable_http_app(
        json_response=True,
        host="0.0.0.0",
        transport_security=security,
    )
