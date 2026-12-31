import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
from fastapi.testclient import TestClient
from mcp import Client
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from pydantic import AnyHttpUrl
from mcp.server.transport_security import TransportSecuritySettings

from app.config import Settings, get_settings
from app.mcp.auth import JwksAccessTokenVerifier
from app.mcp.client import MCPKnowledgeRetriever, MCPToolExecutionError, MCPToolExecutor
from app.mcp.server import build_mcp_server
from app.models import (
    SupportCase,
    Ticket,
    TicketApprovalRecord,
    TicketPriority,
    TicketStatus,
    TicketToolAction,
)


class FakeTokenVerifier:
    async def verify_token(self, token: str):
        return None


def make_access_token(scopes=None):
    return AccessToken(
        token="test-access-token",
        client_id="ticket-ops-test-client",
        scopes=scopes or [
            "mcp:connect",
            "tickets:read",
            "knowledge:read",
            "cases:create",
            "diagnostics:run",
        ],
        subject="test-reviewer",
        resource="https://ticket-ops.example.test/mcp",
        claims={"iss": "https://identity.example.test"},
    )


def approval_hash(tool_name, arguments):
    import hashlib
    import json

    material = json.dumps(
        {"tool_name": tool_name, "arguments": arguments},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def make_server(scopes=None):
    principal = make_access_token(scopes)
    auth_settings = AuthSettings(
        issuer_url=AnyHttpUrl("https://identity.example.test"),
        resource_server_url=AnyHttpUrl("https://ticket-ops.example.test/mcp"),
        required_scopes=["mcp:connect"],
        scopes_supported=[
            "mcp:connect",
            "tickets:read",
            "knowledge:read",
            "cases:create",
            "diagnostics:run",
        ],
        validate_token_resource=True,
    )
    return build_mcp_server(
        settings_override=get_settings(),
        principal_provider=lambda: principal,
        token_verifier=FakeTokenVerifier(),
        auth_settings_override=auth_settings,
    )


def make_ticket(db_session):
    ticket = Ticket(
        requester_email="mcp-test@example.com",
        title="Duplicate invoice payment",
        description="The invoice was charged twice and needs investigation.",
        priority=TicketPriority.HIGH,
        status=TicketStatus.IN_PROGRESS,
        category="billing",
        confidence_score=0.92,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    return ticket


def test_server_advertises_typed_tools_and_client_discovers_them():
    server = make_server()
    executor = MCPToolExecutor(
        settings=Settings(environment="test"),
        client_target=server,
    )

    tools = executor.discover_tools()
    by_name = {tool["name"]: tool for tool in tools}

    assert {
        "search_tickets",
        "get_ticket",
        "search_knowledge_base",
        "create_support_case",
        "run_ticket_diagnostics",
    }.issubset(by_name)
    assert "ticket_id" in by_name["get_ticket"]["input_schema"]["properties"]
    assert "success" in by_name["create_support_case"]["output_schema"]["properties"]
    assert "approval_id" in by_name["create_support_case"]["input_schema"]["properties"]


def test_mcp_read_tools_return_structured_outputs(db_session):
    ticket = make_ticket(db_session)
    server = make_server()
    executor = MCPToolExecutor(
        settings=Settings(environment="test"),
        client_target=server,
    )

    found = executor.call_read_tool(
        "search_tickets",
        {"query": "duplicate invoice", "category": "billing", "limit": 10},
    )
    assert found["execution_mode"] == "mcp"
    assert found["data"]["total"] == 1
    assert found["data"]["tickets"][0]["ticket_id"] == str(ticket.id)

    result = executor.call_read_tool(
        "get_ticket",
        {"ticket_id": str(ticket.id)},
    )
    assert result["data"]["ticket"]["category"] == "billing"


def test_mcp_knowledge_retrieval_returns_source_metadata():
    executor = MCPToolExecutor(
        settings=Settings(environment="test"),
        client_target=make_server(),
    )
    result = executor.call_read_tool(
        "search_knowledge_base",
        {"query": "invoice duplicate charge payment", "category": "billing", "limit": 3},
    )

    assert result["data"]["documents"]
    assert result["data"]["documents"][0]["source"].startswith("knowledge-base/")


def test_approved_support_case_creation_is_idempotent(db_session):
    ticket = make_ticket(db_session)
    approved_arguments = {
        "ticket_id": str(ticket.id),
        "category": "billing",
        "summary": "Create a billing case for the duplicate invoice payment.",
        "evidence_ids": ["billing-duplicate-charge"],
    }
    approval = TicketApprovalRecord(
        id=uuid.uuid4(),
        ticket_id=ticket.id,
        approval_nonce="case-approval-nonce-123456",
        stage="tool_execution",
        tool_name="create_support_case",
        approved_payload_hash=approval_hash("create_support_case", approved_arguments),
        approved=True,
        reviewer="test-reviewer",
        reason="Approved the billing case.",
    )
    db_session.add(approval)
    db_session.commit()

    executor = MCPToolExecutor(
        settings=Settings(environment="test"),
        client_target=make_server(),
    )
    arguments = {
        "ticket_id": str(ticket.id),
        "category": "billing",
        "summary": "Create a billing case for the duplicate invoice payment.",
        "evidence_ids": ["billing-duplicate-charge"],
        "approval_id": str(approval.id),
        "idempotency_key": f"test-case:{approval.id}",
    }

    created = executor.execute("create_support_case", str(ticket.id), arguments)
    replay = executor.execute("create_support_case", str(ticket.id), arguments)

    assert created["data"]["status"] == "created"
    assert created["data"]["support_case_id"]
    assert replay["data"]["idempotent_replay"] is True
    assert db_session.query(SupportCase).filter_by(ticket_id=ticket.id).count() == 1
    assert db_session.query(TicketToolAction).filter_by(approval_id=approval.id).count() == 1

    tampered = dict(arguments)
    tampered["summary"] = "Different support case text that was not approved."
    try:
        executor.execute("create_support_case", str(ticket.id), tampered)
    except MCPToolExecutionError as exc:
        assert exc.code == "IDEMPOTENCY_CONFLICT"
    else:
        raise AssertionError("Expected a reused idempotency key with changed arguments to be rejected.")

    different_key = dict(tampered)
    different_key["idempotency_key"] = f"tampered-case:{approval.id}"
    try:
        executor.execute("create_support_case", str(ticket.id), different_key)
    except MCPToolExecutionError as exc:
        assert exc.code == "APPROVAL_REQUIRED"
    else:
        raise AssertionError("Expected a changed tool payload to fail the stored approval hash.")

    assert db_session.query(SupportCase).filter_by(ticket_id=ticket.id).count() == 1


def test_write_tool_requires_matching_single_use_human_approval(db_session):
    ticket = make_ticket(db_session)
    executor = MCPToolExecutor(
        settings=Settings(environment="test"),
        client_target=make_server(),
    )
    arguments = {
        "ticket_id": str(ticket.id),
        "category": "billing",
        "summary": "Create a billing case for a duplicate invoice payment.",
        "evidence_ids": [],
        "approval_id": str(uuid.uuid4()),
        "idempotency_key": "missing-approval-idempotency",
    }

    try:
        executor.execute("create_support_case", str(ticket.id), arguments)
    except MCPToolExecutionError as exc:
        assert exc.code == "APPROVAL_REQUIRED"
    else:
        raise AssertionError("Expected MCP to reject a write call without an approval record.")

    assert db_session.query(SupportCase).filter_by(ticket_id=ticket.id).count() == 0


def test_mcp_client_rejects_arguments_that_do_not_match_advertised_schema(db_session):
    ticket = make_ticket(db_session)
    executor = MCPToolExecutor(
        settings=Settings(environment="test"),
        client_target=make_server(),
    )
    invalid_arguments = {
        "ticket_id": str(ticket.id),
        "approval_id": str(uuid.uuid4()),
        "idempotency_key": "invalid-schema-idempotency",
        # category, summary and evidence_ids are deliberately absent.
    }

    try:
        executor.execute("create_support_case", str(ticket.id), invalid_arguments)
    except MCPToolExecutionError as exc:
        assert exc.code == "MCP_INVALID_ARGUMENTS"
    else:
        raise AssertionError("Expected input schema validation to reject incomplete arguments.")


def test_mcp_scope_enforcement_denies_write_tools_without_cases_create(db_session):
    ticket = make_ticket(db_session)
    approved_arguments = {
        "ticket_id": str(ticket.id),
        "category": "billing",
        "summary": "Create a billing case for the duplicate invoice payment.",
        "evidence_ids": [],
    }
    approval = TicketApprovalRecord(
        id=uuid.uuid4(),
        ticket_id=ticket.id,
        approval_nonce="scope-check-nonce-123456",
        stage="tool_execution",
        tool_name="create_support_case",
        approved_payload_hash=approval_hash("create_support_case", approved_arguments),
        approved=True,
        reviewer="test-reviewer",
    )
    db_session.add(approval)
    db_session.commit()

    executor = MCPToolExecutor(
        settings=Settings(environment="test"),
        client_target=make_server(["mcp:connect", "tickets:read", "knowledge:read"]),
    )
    arguments = {
        "ticket_id": str(ticket.id),
        "category": "billing",
        "summary": "Create a billing case for the duplicate invoice payment.",
        "evidence_ids": [],
        "approval_id": str(approval.id),
        "idempotency_key": f"scope-case:{approval.id}",
    }

    try:
        executor.execute("create_support_case", str(ticket.id), arguments)
    except MCPToolExecutionError as exc:
        assert exc.code == "INSUFFICIENT_SCOPE"
    else:
        raise AssertionError("Expected MCP scope enforcement to reject the write call.")

    assert db_session.query(SupportCase).filter_by(ticket_id=ticket.id).count() == 0


def test_mcp_server_exposes_streamable_http_and_protected_resource_metadata():
    server = make_server()
    app = server.streamable_http_app(
        json_response=True,
        host="0.0.0.0",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["testserver"],
            allowed_origins=[],
        ),
    )
    routes = {route.path for route in app.routes}
    metadata_path = next(
        route for route in routes if "oauth-protected-resource" in route
    )

    assert "/mcp" in routes
    with TestClient(app) as http_client:
        metadata = http_client.get(metadata_path)
        assert metadata.status_code == 200
        assert metadata.json()["resource"] == "https://ticket-ops.example.test/mcp"
        unauthenticated = http_client.get("/mcp")
        assert unauthenticated.status_code == 401


def test_jwks_verifier_checks_signature_issuer_audience_expiry_and_scopes():
    shared_secret = "local-test-signing-secret"
    issuer = "https://identity.example.test"
    audience = "https://ticket-ops.example.test/mcp"

    class FakeJwksClient:
        def get_signing_key_from_jwt(self, token):
            return SimpleNamespace(key=shared_secret)

    settings = Settings(
        mcp_auth_issuer_url=issuer,
        mcp_resource_server_url=audience,
        mcp_auth_jwks_url=f"{issuer}/.well-known/jwks.json",
        mcp_jwt_algorithms="HS256",
    )
    verifier = JwksAccessTokenVerifier(settings, jwks_client=FakeJwksClient())
    claims = {
        "iss": issuer,
        "aud": audience,
        "sub": "service-account",
        "client_id": "ticket-ops-worker",
        "scope": "mcp:connect tickets:read cases:create",
        "iat": datetime.now(timezone.utc),
        "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
    }
    signed_token = jwt.encode(claims, shared_secret, algorithm="HS256")

    verified = asyncio.run(verifier.verify_token(signed_token))
    assert verified is not None
    assert verified.client_id == "ticket-ops-worker"
    assert "cases:create" in verified.scopes

    invalid_audience = dict(claims)
    invalid_audience["aud"] = "https://wrong-resource.example.test/mcp"
    wrong_token = jwt.encode(invalid_audience, shared_secret, algorithm="HS256")
    assert asyncio.run(verifier.verify_token(wrong_token)) is None

    wrong_signature = jwt.encode(claims, "different-signing-key", algorithm="HS256")
    assert asyncio.run(verifier.verify_token(wrong_signature)) is None

    expired_claims = dict(claims)
    expired_claims["exp"] = datetime.now(timezone.utc) - timedelta(minutes=1)
    expired_token = jwt.encode(expired_claims, shared_secret, algorithm="HS256")
    assert asyncio.run(verifier.verify_token(expired_token)) is None


def test_approved_read_only_diagnostics_returns_checks_and_idempotent_replay(db_session):
    ticket = make_ticket(db_session)
    approved_arguments = {"ticket_id": str(ticket.id)}
    approval = TicketApprovalRecord(
        id=uuid.uuid4(),
        ticket_id=ticket.id,
        approval_nonce="diagnostics-approval-nonce-123456",
        stage="tool_execution",
        tool_name="run_ticket_diagnostics",
        approved_payload_hash=approval_hash(
            "run_ticket_diagnostics",
            approved_arguments,
        ),
        approved=True,
        reviewer="test-reviewer",
        reason="Approved read-only ticket checks.",
    )
    db_session.add(approval)
    db_session.commit()

    executor = MCPToolExecutor(
        settings=Settings(environment="test"),
        client_target=make_server(),
    )
    arguments = {
        "ticket_id": str(ticket.id),
        "approval_id": str(approval.id),
        "idempotency_key": f"diagnostics:{approval.id}",
    }

    result = executor.execute("run_ticket_diagnostics", str(ticket.id), arguments)
    replay = executor.execute("run_ticket_diagnostics", str(ticket.id), arguments)

    assert result["data"]["execution_mode"] == "ticket_record_inspection"
    assert {check["name"] for check in result["data"]["checks"]} == {
        "title_present",
        "description_present",
        "category_assigned",
    }
    assert replay["data"]["idempotent_replay"] is True
    assert db_session.query(TicketToolAction).filter_by(approval_id=approval.id).count() == 1


def test_langgraph_knowledge_retriever_consumes_the_mcp_search_tool():
    executor = MCPToolExecutor(
        settings=Settings(environment="test"),
        client_target=make_server(),
    )
    retriever = MCPKnowledgeRetriever(executor)

    documents = retriever.search(
        query="invoice duplicate payment refund",
        category="billing",
        limit=3,
    )

    assert documents
    assert documents[0].category == "billing"
    assert documents[0].id == "billing-duplicate-charge"
    assert documents[0].source.startswith("knowledge-base/")
