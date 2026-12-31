# Autonomous AI Ticket Operations Platform

A checkpointed support-ticket platform built with FastAPI, Celery, LangGraph and the Model Context Protocol (MCP). It classifies tickets, retrieves supporting guidance, plans category-specific resolutions, pauses for human approval, and can consume separately hosted MCP tools through an authenticated MCP client.

The MCP server is a separate service from the ticket API. It exposes typed ticket, knowledge, case-creation and diagnostic tools over Streamable HTTP. The server is an OAuth 2.1 resource server: it validates access tokens issued by an external identity provider and does not mint production credentials itself.

## Current implementation

- FastAPI ticket intake and CRUD endpoints backed by PostgreSQL and SQLAlchemy.
- Celery + Redis for asynchronous intake and graph execution.
- Heuristic and OpenAI-backed classifiers behind one interface.
- Conditional LangGraph routing for low-confidence review, retrieval outcomes, and billing, technical, account, and general resolution paths.
- A deterministic local knowledge retriever for offline development, plus a LangGraph `MCPKnowledgeRetriever` adapter that discovers and invokes `search_knowledge_base` through MCP when the remote MCP server is configured.
- Persistent graph checkpoints using SQLite locally and PostgreSQL for configured deployments.
- Human approval interrupts before retrieval for low-confidence tickets and before each write/diagnostic tool action. Decisions are bound to one-time nonces and a hash of the exact proposed tool name and arguments, then stored in the database.
- A standalone MCP server using the official Python SDK and Streamable HTTP.
- An MCP client adapter in the LangGraph worker. It discovers tools from the server, validates advertised input and output JSON Schemas, invokes tools through MCP, and consumes structured results.
- OAuth 2.1 resource-server authentication using signed JWTs, issuer/JWKS validation, audience/resource checks, and scope enforcement.
- OAuth client-credentials authentication from the worker to the MCP server when MCP is configured.
- Five MCP tools with typed contracts and structured error responses.
- Idempotency and durable invocation audit records for write/diagnostic actions.
- An explicitly local simulated executor for development when MCP_SERVER_URL is unset. Production mode fails closed if the MCP endpoint is not configured.

## Workflow architecture

```mermaid
flowchart TD
    S([START]) --> C[classify]
    C -->|confidence at or above threshold| R[retrieve_knowledge]
    C -->|low confidence| CR[confidence_review interrupt]
    CR -->|approved| R
    CR -->|rejected| E[escalate]
    R -->|no matching evidence| E
    R -->|billing| B[billing_resolution]
    R -->|technical| T[technical_resolution]
    R -->|account| A[account_resolution]
    R -->|general| G[general_resolution]
    B --> H[human_approval interrupt]
    T --> H
    A --> H
    G --> H
    H -->|approved| D{MCP tool dispatch}
    H -->|rejected| E
    D -->|billing, account, general| SC[create_support_case]
    D -->|technical| DG[run_ticket_diagnostics]
    SC -->|success| F[finalize]
    DG -->|success| F
    SC -->|failure| E
    DG -->|failure| E
    F --> Z([END])
    E --> Z
```

The local development graph uses the local retriever and simulated executor. When MCP_SERVER_URL is configured, the LangGraph retrieval node calls `search_knowledge_base` through the MCP client and the approved execution nodes call the remote write/diagnostic tools. The graph does not bypass MCP by calling server functions directly.

## MCP server and client

### Server

The standalone server is implemented in `app/mcp/server.py` and is exposed as a Streamable HTTP ASGI app from `app/mcp/asgi.py`.

| MCP tool | Scope | Purpose |
|---|---|---|
| `search_tickets` | `tickets:read` | Search tickets by text, category and status. |
| `get_ticket` | `tickets:read` | Retrieve a ticket's non-contact fields and lifecycle state. |
| `search_knowledge_base` | `knowledge:read` | Retrieve relevant guidance with document IDs and source metadata. |
| `create_support_case` | `cases:create` | Create an internal support case after matching human approval. |
| `run_ticket_diagnostics` | `diagnostics:run` | Run approved read-only consistency checks against the ticket record. |

Each tool exposes an input schema generated from typed Python parameters and an output schema generated from its Pydantic response model. Tool responses use stable fields such as `success`, structured result fields, and an optional error object containing a code, message and retryable flag.

The MCP server also enforces the base `mcp:connect` scope on HTTP requests. Each tool checks its own required scope. Ticket search does not return requester email addresses.

### Client

`app/mcp/client.py` implements the LangGraph-side adapter. It uses the MCP Python SDK's client-credentials OAuth flow for remote HTTP connections and supports in-process clients for deterministic tests.

For each call, it:

1. Connects to the configured MCP endpoint.
2. Discovers the currently advertised tool definitions.
3. Checks the local execution allowlist.
4. Validates arguments against the server's advertised input schema.
5. Invokes the tool through the MCP protocol.
6. Validates the structured response against the advertised output schema.
7. Converts protocol, authentication, tool and transport failures into bounded application errors.

The worker retries only retryable transport failures. Write operations reuse a stable idempotency key so a lost response can be replayed without creating a duplicate case.

### OAuth and authorization

The MCP server is an OAuth 2.1 protected resource, not an identity provider. Configure an external authorization server / identity provider and supply its issuer and JWKS endpoint. The server validates:

- JWT signature against keys from the configured JWKS endpoint.
- An explicit signing-algorithm allowlist.
- Issuer, audience/resource, expiry and required subject claims.
- Client identity and granted scopes.

The LangGraph worker uses an OAuth client-credentials grant with a registered service client. The requested resource indicator must match `MCP_RESOURCE_SERVER_URL`, and the token must include the scopes required by the operation.

The ticket approval REST API still uses a shared `APPROVAL_API_TOKEN` gate. The submitted reviewer string is an audit label, not a verified human identity. A real deployment should put that endpoint behind an identity-aware gateway or user authentication provider with reviewer roles, audit retention and secret rotation.

### Human approval and write-tool safety

Write and diagnostic tools require an unused `TicketApprovalRecord` that matches the ticket, approval ID, graph approval stage and exact tool name. The graph exposes a one-time approval nonce; the approval endpoint rejects stale nonces, preventing an old approval request from authorizing a later graph step.

The MCP service recomputes and verifies the approved-arguments hash before execution, then consumes the approval record when it stores the corresponding tool-action audit row. Unique database constraints protect approval IDs, tool approvals and idempotency keys. Repeated calls with the same idempotency key and same arguments return the existing result; calls that alter the approved arguments are rejected.

### Tool execution boundaries

- `create_support_case` writes an internal support-case record to the Ticket Ops database. It does not issue refunds, reset passwords, alter customer accounts or call a third-party ticketing system.
- `run_ticket_diagnostics` performs read-only consistency checks on the ticket record. It does not inspect production infrastructure, deploy services or query external monitoring platforms.
- The local simulated executor creates no external or database side effects. It is used only when MCP_SERVER_URL is unset outside production.
- Live integrations to payment, identity, monitoring or third-party ticketing platforms are not connected.

## Project structure

```
app/
  agents/
    classifier.py
    openai_classifier.py
    retrieval.py
    tools.py                 Local simulated executor and tool protocol
    checkpointing.py         SQLite/PostgreSQL LangGraph saver
    graph.py                 Conditional graph and MCP tool dispatch
  mcp/
    asgi.py                  Uvicorn entry point
    server.py                MCPServer, tool registration and execution
    auth.py                  JWT/JWKS resource-server verifier
    client.py                OAuth MCP client, discovery and invocation
    schemas.py               Typed MCP output contracts
  routers/
    tickets.py               Ticket CRUD and human approval API
  tasks.py                   Celery intake, graph execution and resume tasks
  config.py                  Environment-driven settings
  models.py                  Ticket, approval, case and MCP audit tables
tests/
  test_graph.py              Graph routing, approval and checkpoint tests
  test_tasks.py              Celery and approval-resumption tests
  test_mcp.py                MCP discovery, schemas, auth, tools and idempotency
```

## Local setup

Requirements: Python 3.12, Docker Compose. An OpenAI API key is optional. The project can run in local simulation mode without an OAuth provider or MCP service.

```bash
cp .env.example .env
docker compose up --build
```

The ticket API is available at http://localhost:8000. Interactive API documentation is available at http://localhost:8000/docs.

### Enable the MCP service

Configure the following values in `.env` using an OAuth 2.1 authorization server / identity provider:

- `MCP_AUTH_ISSUER_URL`: issuer URL that publishes the authorization-server metadata.
- `MCP_AUTH_JWKS_URL`: trusted JWKS endpoint for verifying access-token signatures.
- `MCP_RESOURCE_SERVER_URL`: public MCP resource URI, including the `/mcp` path; it must match the access-token audience/resource indicator.
- `MCP_CLIENT_OAUTH_ISSUER`, `MCP_CLIENT_ID`, `MCP_CLIENT_SECRET`: registered worker service client credentials.
- `MCP_SERVER_URL`: internal Docker URL for the worker, normally `http://mcp:8001/mcp`.
- `MCP_CLIENT_SCOPES`: the scopes granted to the worker service client.
- `MCP_ALLOWED_HOSTS` and `MCP_ALLOWED_ORIGINS`: explicit Host and Origin allowlists. Add the deployed hostname and trusted browser origins.
- `MCP_ALLOW_INSECURE_HTTP`: leave false in production. It can be enabled only for isolated local development over a private Docker bridge without TLS.

The service client must be granted `mcp:connect`, `tickets:read`, `knowledge:read`, `cases:create` and `diagnostics:run`. Configure `APPROVAL_API_TOKEN` with a separate long random secret for the approval REST endpoint.

For local Docker-only HTTP, set `MCP_ALLOW_INSECURE_HTTP=true` on the worker and keep the MCP port private to the Compose network. Do not use this flag for a public endpoint. For deployment, put the service behind HTTPS and add the public host and trusted browser origins to the allowlists.

Start the optional MCP resource server profile:

```bash
docker compose --profile mcp up --build
```

The MCP endpoint is served on port 8001 at `/mcp`. The protected-resource metadata route is published according to RFC 9728 using the configured `MCP_RESOURCE_SERVER_URL`. Do not expose port 8001 publicly without HTTPS, valid OAuth metadata and firewall/gateway controls.

If the identity-provider settings are absent, the MCP service intentionally fails to start rather than accepting unauthenticated production requests. Leave `MCP_SERVER_URL` empty to use the local simulated executor during development.

## Ticket API

| Method | Path | Description |
|---|---|---|
| GET | /health | Liveness check |
| POST | /api/v1/tickets | Create a ticket and enqueue intake |
| GET | /api/v1/tickets | List tickets with status and pagination filters |
| GET | /api/v1/tickets/{id} | Get a ticket |
| GET | /api/v1/tickets/{id}/approval | Inspect the exact pending graph approval |
| POST | /api/v1/tickets/{id}/approval | Submit an approval/rejection and resume the saved graph |
| PATCH | /api/v1/tickets/{id} | Partially update a ticket |

Approval request body:

```json
{
  "approved": true,
  "reviewer": "operations-reviewer",
  "approval_nonce": "<nonce returned by GET /api/v1/tickets/{id}/approval>",
  "reason": "Evidence and proposed action reviewed."
}
```

The approval request must include the configured `X-Approval-Token` header. The `approval_nonce` must match the currently pending graph interrupt.

## Running tests

```bash
pip install -r requirements-dev.txt
pytest -v
```

Tests use SQLite, a temporary SQLite checkpoint store, deterministic classifiers/retrievers and an in-process MCP server. They do not require an external OAuth provider, live identity-provider credentials, OpenAI calls or external support systems. They cover MCP tool discovery, input/output schemas, read invocation, approval-gated writes, scope enforcement, JWT verification, error responses, idempotent replay, graph resumption and failure escalation.

## Known limitations

- The default retrieval corpus is a small in-repository demonstration knowledge base, not a production Qdrant/vector-search deployment.
- OAuth verification is implemented against an externally managed issuer/JWKS. A live enterprise IdP registration, key rotation and authorization-policy review must be configured and validated by the deployment owner.
- The shared approval token is an API gate, not per-user authentication. The reviewer field is not verified identity or role membership.
- Tool execution is limited to Ticket Ops database operations. There are no real payment, account, infrastructure-monitoring, Slack or third-party ticketing integrations.
- Technical diagnostics inspect ticket-record consistency only; they are not production observability or infrastructure diagnostics.
- The PostgreSQL checkpointer and MCP audit tables require deployment-level migration, backup, retention, concurrency and access-control policies. The current app still uses metadata-based table creation rather than Alembic migrations.
- OpenAI classifier parsing and failure handling are unit tested with a fake client. A real network call to OpenAI has not been verified by the test suite.
- Production readiness, external IdP interoperability, live deployment, load testing and formal retrieval/decision evaluation remain unverified.
