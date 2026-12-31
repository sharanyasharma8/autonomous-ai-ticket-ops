# Autonomous AI Ticket Operations Platform

A checkpointed ticket-processing backend built with FastAPI, Celery, and LangGraph. It classifies support tickets, retrieves supporting guidance, routes tickets to category-specific resolution paths, pauses for human approval, and resumes from saved graph state.

The default knowledge base is local and deterministic. Tool execution is intentionally simulated: the project does not issue refunds, reset credentials, change production services, or call external operations systems.

## Current implementation

- FastAPI ticket intake and CRUD endpoints backed by PostgreSQL and SQLAlchemy.
- Celery + Redis for asynchronous intake and graph execution.
- Heuristic and OpenAI-backed classifier implementations behind one interface.
- Conditional graph routing for low-confidence review and category-specific resolution.
- A local retrieval layer with evidence IDs, titles, content, and source references.
- Separate billing, technical, account, and general resolution nodes.
- A human-approval interrupt before tool execution, with an additional review interrupt for low-confidence classification.
- Four allowlisted tool-execution nodes. The default executor returns simulated receipts and has no external side effects.
- Checkpoint persistence and resumability. PostgreSQL deployments use LangGraph's PostgreSQL checkpointer; local SQLite runs use a separate SQLite checkpoint file.
- A token-protected REST endpoint for submitting a human approval or rejection and resuming the paused graph.
- Pytest coverage for conditional routing, retrieval, approval gates, tool dispatch, checkpoint resumption, tasks, and API behavior.

## Workflow graph

The graph in this change replaces the linear classify → route pipeline.

```mermaid
flowchart TD
    S([START]) --> C[classify]
    C -->|confidence at or above threshold| R[retrieve_knowledge]
    C -->|low confidence| CR[confidence_review]
    CR -->|approved| R
    CR -->|rejected| E[escalate]
    R -->|no matching evidence| E
    R -->|billing| B[billing_resolution]
    R -->|technical| T[technical_resolution]
    R -->|account| A[account_resolution]
    R -->|general| G[general_resolution]
    B --> H[human_approval]
    T --> H
    A --> H
    G --> H
    H -->|billing approved| XB[execute_billing_tool]
    H -->|technical approved| XT[execute_technical_tool]
    H -->|account approved| XA[execute_account_tool]
    H -->|general approved| XG[execute_general_tool]
    H -->|rejected| E
    XB --> F[finalize]
    XT --> F
    XA --> F
    XG --> F
    F --> Z([END])
    E --> Z
```

### Approval and resumability

LangGraph interrupts the run at two explicit human decision points:

1. Low-confidence classification must be approved before retrieval and resolution continue.
2. A category-specific tool proposal must be approved before its tool node executes.

Each graph run uses a stable thread ID derived from the ticket ID. Checkpoints preserve state across worker invocations. The approval endpoint resumes that same thread using the supplied human decision; it does not restart classification from the beginning.

PostgreSQL is used for durable checkpoints when DATABASE_URL points to PostgreSQL. SQLite development and test runs use CHECKPOINT_DB_PATH. The PostgreSQL checkpointer tables are managed by LangGraph and are separate from the tickets table.

The approval endpoint requires the X-Approval-Token header to match APPROVAL_API_TOKEN. Set a long, unique value before enabling approval. The reviewer field is retained as an audit label in checkpoint state; it is not an authenticated identity or a substitute for an identity provider and role-based access control.

### Tool execution boundary

The graph has distinct tool nodes for billing cases, technical diagnostics, account-verification cases, and general support follow-ups. The default SimulatedTicketToolExecutor is allowlisted and returns deterministic SIM references. It does not connect to real payment, identity, monitoring, or support platforms. A real integration should replace the executor implementation, add its own credentials and observability, and retain the human approval gate.

## Project structure

```
app/
  agents/
    classifier.py         Classifier interface and heuristic classifier
    openai_classifier.py  Optional LLM classifier
    retrieval.py          Local knowledge retriever and document schema
    tools.py              Allowlisted simulated ticket tools
    checkpointing.py      SQLite/PostgreSQL checkpoint selection
    graph.py              Conditional LangGraph workflow
  routers/
    tickets.py            Ticket CRUD and approval endpoint
  tasks.py                Celery intake, graph execution, and resume tasks
  config.py                Environment-driven settings
  models.py                SQLAlchemy ticket model
  schemas.py               Pydantic request/response schemas
tests/
  test_graph.py            Routing, retrieval, approval, tools, checkpoint tests
  test_tasks.py            Celery task and resumability tests
```

## Local setup

Requirements: Python 3.12, Docker Compose, and an OpenAI API key only when testing live LLM classification.

```bash
cp .env.example .env
```

Set a long, unique APPROVAL_API_TOKEN in .env before using the approval endpoint, then start the services:

```bash
docker compose up --build
```

The API is available at http://localhost:8000. Interactive API documentation is available at http://localhost:8000/docs.

For local SQLite development without Docker:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
DATABASE_URL=sqlite:///./dev.db uvicorn app.main:app --reload
```

## API endpoints

| Method | Path | Description |
|---|---|---|
| GET | /health | Liveness check |
| POST | /api/v1/tickets | Create a ticket and enqueue intake |
| GET | /api/v1/tickets | List tickets with status and pagination filters |
| GET | /api/v1/tickets/{id} | Get a ticket |
| GET | /api/v1/tickets/{id}/approval | Inspect a pending approval using the approval token |
| PATCH | /api/v1/tickets/{id} | Partially update a ticket |
| POST | /api/v1/tickets/{id}/approval | Submit an approval/rejection and resume the saved graph |

Approval request body:

```json
{
  "approved": true,
  "reviewer": "operations-reviewer",
  "reason": "Evidence and proposed action reviewed."
}
```

The request must include the configured X-Approval-Token header.

A low-confidence ticket may require two separate decisions: first to proceed with evidence retrieval, then to authorize the proposed tool action. A high-confidence ticket reaches the tool-action approval gate directly. Rejections or missing retrieval evidence leave the ticket escalated.

## Running tests

```bash
pip install -r requirements-dev.txt
pytest -v
```

Tests use SQLite and a separate temporary SQLite checkpoint store. They exercise deterministic local classifiers, retrievers, and tool executors; they do not make live OpenAI or external-tool calls.

## Known limitations

- The default retrieval corpus is a small in-repository demonstration knowledge base, not a production Qdrant/vector-search deployment.
- Tool nodes execute only simulated, allowlisted operations. No real ticketing, payment, identity, monitoring, or Slack integration is connected.
- Human approval is submitted through a token-protected REST API. A Slack or web approval UI and reviewer identity provider are not implemented.
- The shared approval token is a basic endpoint gate, not per-user authentication or role-based authorization. Deployments need identity-aware access control, audit retention, and secret rotation.
- The PostgreSQL checkpointer is appropriate for durable worker restarts, but deployment-level concurrency, retention, access control, and backup policies still require operational validation.
- OpenAI classifier parsing and failure handling are unit tested with a fake client. A real network call to OpenAI has not been verified by the test suite.
- API authentication/authorization beyond the approval-token gate, Alembic migrations, production observability, formal graph evaluation, and load testing remain future work.
