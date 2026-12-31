"""LangGraph-side MCP client with dynamic discovery and schema validation."""
import asyncio
import logging
from collections.abc import Mapping
from typing import Any

import jsonschema
from mcp import Client, ConnectionClosedError, MCPError, RequestTimeoutError
from mcp.client.oauth import ClientCredentialsAuth, OAuthError

from app.agents.retrieval import KnowledgeDocument
from app.agents.tools import SUPPORTED_TOOLS
from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

READ_ONLY_MCP_TOOLS = frozenset(
    {"search_tickets", "get_ticket", "search_knowledge_base"}
)
MCP_TOOL_ALLOWLIST = SUPPORTED_TOOLS | READ_ONLY_MCP_TOOLS


class MCPToolExecutionError(RuntimeError):
    """Safe, structured failure raised when an MCP call cannot be completed."""

    def __init__(self, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class MCPToolExecutor:
    """Discover MCP tools at runtime, validate both schemas, and invoke the protocol."""

    def __init__(self, settings: Settings | None = None, client_target: Any = None):
        self.settings = settings or get_settings()
        self.client_target = client_target or self.settings.mcp_server_url
        if self.client_target is None:
            raise ValueError("MCP_SERVER_URL must be configured to use the MCP executor.")

        self.auth = None
        if isinstance(self.client_target, str):
            issuer = self.settings.mcp_client_oauth_issuer
            client_id = self.settings.mcp_client_id
            client_secret = self.settings.mcp_client_secret
            if (
                not issuer
                or not client_id
                or client_secret is None
                or not client_secret.get_secret_value()
            ):
                raise ValueError(
                    "MCP_CLIENT_OAUTH_ISSUER, MCP_CLIENT_ID, and MCP_CLIENT_SECRET "
                    "are required for the worker's OAuth client-credentials flow."
                )
            scopes = [
                item.strip()
                for item in self.settings.mcp_client_scopes.split()
                if item.strip()
            ]
            self.auth = ClientCredentialsAuth(
                self.client_target,
                issuer=issuer,
                client_id=client_id,
                client_secret=client_secret.get_secret_value(),
                scopes=scopes,
                resource=self.settings.mcp_resource_server_url or self.client_target,
                allow_insecure_http=self.settings.mcp_allow_insecure_http,
            )

    def _new_client(self):
        if isinstance(self.client_target, str):
            return Client(self.client_target, auth=self.auth)
        return Client(self.client_target)

    async def _discover_tools(self) -> list[Any]:
        async with self._new_client() as client:
            response = await client.list_tools()
            return response.tools

    def discover_tools(self) -> list[dict[str, Any]]:
        """Return tool names and schemas from a live MCP protocol connection."""
        try:
            tools = asyncio.run(self._discover_tools())
        except Exception as exc:
            raise MCPToolExecutionError(
                "MCP_DISCOVERY_FAILED",
                "Unable to discover tools from the configured MCP server.",
                retryable=True,
            ) from exc

        return [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.input_schema,
                "output_schema": tool.output_schema,
            }
            for tool in tools
        ]

    async def _invoke_once(
        self,
        tool_name: str,
        arguments: dict[str, object],
    ) -> dict[str, object]:
        """Invoke one tool and raise application errors only after session cleanup."""
        failure: MCPToolExecutionError | None = None
        payload: dict[str, object] | None = None

        async with self._new_client() as client:
            tools = (await client.list_tools()).tools
            tool = next((item for item in tools if item.name == tool_name), None)

            if tool is None:
                failure = MCPToolExecutionError(
                    "MCP_TOOL_NOT_FOUND",
                    f"The MCP server does not advertise the requested tool: {tool_name}.",
                )
            elif tool_name not in MCP_TOOL_ALLOWLIST:
                failure = MCPToolExecutionError(
                    "MCP_TOOL_NOT_ALLOWED",
                    "The requested tool is not in the Ticket Ops MCP allowlist.",
                )
            else:
                try:
                    jsonschema.validate(instance=arguments, schema=tool.input_schema)
                except jsonschema.ValidationError:
                    failure = MCPToolExecutionError(
                        "MCP_INVALID_ARGUMENTS",
                        "Tool arguments do not match the schema advertised by the MCP server.",
                    )

                if failure is None:
                    result = await client.call_tool(tool_name, arguments)
                    if result.is_error:
                        message = "The MCP server returned an error for the tool invocation."
                        for item in result.content:
                            text_value = getattr(item, "text", None)
                            if isinstance(text_value, str) and text_value:
                                message = text_value[:500]
                                break
                        failure = MCPToolExecutionError("MCP_TOOL_ERROR", message)
                    else:
                        structured = result.structured_content
                        if not isinstance(structured, dict):
                            failure = MCPToolExecutionError(
                                "MCP_INVALID_OUTPUT",
                                "The MCP server did not return the structured output required by its contract.",
                            )
                        else:
                            if tool.output_schema:
                                try:
                                    jsonschema.validate(
                                        instance=structured,
                                        schema=tool.output_schema,
                                    )
                                except jsonschema.ValidationError:
                                    failure = MCPToolExecutionError(
                                        "MCP_INVALID_OUTPUT",
                                        "The MCP server response did not match its advertised output schema.",
                                    )
                            if failure is None:
                                payload = structured

        # Raising inside the SDK's AnyIO task group wraps the application exception
        # in an ExceptionGroup. Raise only after the Client context has closed.
        if failure is not None:
            raise failure
        if payload is None:
            raise MCPToolExecutionError(
                "MCP_INVALID_OUTPUT",
                "The MCP server returned no structured payload.",
            )

        if payload.get("success") is not True:
            error = payload.get("error")
            error = error if isinstance(error, dict) else {}
            raise MCPToolExecutionError(
                str(error.get("code") or "MCP_OPERATION_REJECTED"),
                str(error.get("message") or "The MCP server rejected the operation."),
                bool(error.get("retryable", False)),
            )

        data = {
            key: value
            for key, value in payload.items()
            if key not in {"success", "error"}
        }
        return {
            "tool_name": tool_name,
            "status": "completed",
            "execution_mode": "mcp",
            "external_side_effects": tool_name == "create_support_case",
            "data": data,
        }

    async def _invoke_with_retry(
        self,
        tool_name: str,
        arguments: dict[str, object],
    ) -> dict[str, object]:
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                return await self._invoke_once(tool_name, arguments)
            except MCPToolExecutionError as exc:
                if not exc.retryable or attempt == 1:
                    raise
                last_error = exc
            except OAuthError as exc:
                raise MCPToolExecutionError(
                    "MCP_AUTHORIZATION_FAILED",
                    "The worker could not obtain or use an OAuth access token for the MCP server.",
                ) from exc
            except (RequestTimeoutError, ConnectionClosedError, TimeoutError, ConnectionError, OSError) as exc:
                last_error = exc
                if attempt == 1:
                    break
            except MCPError as exc:
                raise MCPToolExecutionError(
                    "MCP_PROTOCOL_ERROR",
                    "The MCP server returned a protocol error.",
                    retryable=False,
                ) from exc
            except Exception as exc:
                raise MCPToolExecutionError(
                    "MCP_CLIENT_FAILURE",
                    "The MCP client could not complete the tool invocation.",
                    retryable=False,
                ) from exc

            await asyncio.sleep(0.2 * (attempt + 1))

        raise MCPToolExecutionError(
            "MCP_TRANSPORT_UNAVAILABLE",
            "The MCP server could not be reached after a safe retry.",
            retryable=True,
        ) from last_error

    def call_read_tool(self, tool_name: str, arguments: Mapping[str, object]) -> dict[str, object]:
        """Invoke an allowlisted read-only MCP tool without a write approval."""
        if tool_name not in READ_ONLY_MCP_TOOLS:
            raise MCPToolExecutionError(
                "MCP_TOOL_NOT_ALLOWED",
                "Only read-only tools may be invoked through call_read_tool.",
            )
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._invoke_with_retry(tool_name, dict(arguments)))
        raise RuntimeError("MCPToolExecutor is synchronous and cannot run inside an active event loop.")

    def execute(
        self,
        tool_name: str,
        ticket_id: str,
        arguments: Mapping[str, object],
    ) -> dict[str, object]:
        """Invoke an approved write tool from the synchronous LangGraph worker."""
        if tool_name not in SUPPORTED_TOOLS:
            raise MCPToolExecutionError(
                "MCP_TOOL_NOT_ALLOWED",
                "The requested tool is not in the Ticket Ops write-tool allowlist.",
            )
        payload = dict(arguments)
        if payload.get("ticket_id") != ticket_id:
            raise MCPToolExecutionError(
                "MCP_TICKET_MISMATCH",
                "The graph ticket identifier does not match the tool arguments.",
            )
        if not payload.get("approval_id") or not payload.get("idempotency_key"):
            raise MCPToolExecutionError(
                "MCP_APPROVAL_REQUIRED",
                "A persisted human approval and idempotency key are required before execution.",
            )

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._invoke_with_retry(tool_name, payload))
        raise RuntimeError(
            "MCPToolExecutor.execute() is synchronous and cannot run inside an active event loop."
        )



class MCPKnowledgeRetriever:
    """KnowledgeRetriever adapter that fetches evidence through MCP tools/call."""

    def __init__(self, executor: MCPToolExecutor):
        self.executor = executor

    def search(
        self, query: str, category: str, limit: int = 3
    ) -> list[KnowledgeDocument]:
        result = self.executor.call_read_tool(
            "search_knowledge_base",
            {"query": query, "category": category, "limit": limit},
        )
        documents = result.get("data", {}).get("documents", [])
        if not isinstance(documents, list):
            raise MCPToolExecutionError(
                "MCP_INVALID_KNOWLEDGE_OUTPUT",
                "The MCP knowledge tool did not return a document list.",
            )

        parsed: list[KnowledgeDocument] = []
        for document in documents:
            if not isinstance(document, dict):
                raise MCPToolExecutionError(
                    "MCP_INVALID_KNOWLEDGE_OUTPUT",
                    "The MCP knowledge tool returned a malformed document.",
                )
            parsed.append(
                KnowledgeDocument(
                    id=str(document["document_id"]),
                    category=str(document["category"]),
                    title=str(document["title"]),
                    content=str(document["content"]),
                    source=str(document["source"]),
                )
            )
        return parsed


def default_mcp_tool_executor(settings: Settings | None = None):
    """Use the remote MCP client when configured; keep local simulation explicit by default."""
    active_settings = settings or get_settings()
    if active_settings.mcp_server_url and active_settings.mcp_server_url.strip():
        return MCPToolExecutor(active_settings)
    if active_settings.environment.lower() == "production":
        raise RuntimeError("MCP_SERVER_URL must be configured in production.")
    logger.warning("MCP_SERVER_URL is unset; using the local simulated tool executor.")
    from app.agents.tools import SimulatedTicketToolExecutor

    return SimulatedTicketToolExecutor()
