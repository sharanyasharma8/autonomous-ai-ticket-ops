# Autonomous AI Ticket Operations Platform

A backend system that ingests support/operations tickets and, eventually,
autonomously classifies, routes, and resolves them using retrieval-augmented
generation with human-in-the-loop approval for low-confidence decisions.

This repository is built incrementally and documented honestly: **this
README only describes functionality that currently exists.** Planned
functionality is listed separately under [Roadmap](#roadmap) and is not
implemented yet.

## Current status: Phase 1 — Backend Foundation

Implemented so far:

- FastAPI application with a `/health` endpoint
- PostgreSQL-backed `Ticket` model (SQLAlchemy 2.0)
- CRUD API for tickets: create, list (with status filter + pagination),
  get by id, partial update
- Pydantic v2 request/response schemas, separate from the ORM model
- pytest test suite (14 tests) covering the API's happy paths, validation
  errors, filtering, and status-transition side effects
- Docker Compose setup for local Postgres + the API

Not yet implemented (see [Roadmap](#roadmap)): async processing
(Redis/Celery), AI classification, routing/decision logic, RAG retrieval,
Slack approval workflow, cloud deployment, evaluation harness, load testing.

## Tech stack (current)

- Python 3.12
- FastAPI
- SQLAlchemy 2.0
- PostgreSQL 16
- Pydantic v2
- pytest
- Docker / Docker Compose

## Project structure

```
app/
  main.py          FastAPI app, startup table creation, /health
  config.py        Pydantic-settings configuration
  database.py      SQLAlchemy engine/session setup
  models.py        Ticket ORM model, TicketStatus/TicketPriority enums
  schemas.py        Pydantic request/response schemas
  crud.py          Data-access functions used by routes (and, later,
                   by Celery workers / LangGraph nodes)
  routers/
    tickets.py     Ticket CRUD endpoints
tests/
  conftest.py      In-memory SQLite fixtures, TestClient with get_db override
  test_tickets.py  API test suite
```

## Running locally

### Option A: Docker Compose (recommended, matches production config)

```bash
docker compose up --build
```

API available at `http://localhost:8000`. Interactive docs at
`http://localhost:8000/docs`.

### Option B: Local virtualenv against SQLite (fast iteration, no Docker)

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
DATABASE_URL=sqlite:///./dev.db uvicorn app.main:app --reload
```

## API endpoints

| Method | Path                     | Description                          |
|--------|--------------------------|---------------------------------------|
| GET    | `/health`                | Liveness check                        |
| POST   | `/api/v1/tickets`        | Create a ticket                       |
| GET    | `/api/v1/tickets`        | List tickets (`status`, `limit`, `offset` query params) |
| GET    | `/api/v1/tickets/{id}`   | Get a single ticket                   |
| PATCH  | `/api/v1/tickets/{id}`   | Partially update a ticket             |

There is intentionally no `DELETE` endpoint — tickets are treated as audit
records from Phase 1 onward, in anticipation of the Phase 4 audit log.

## Running tests

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -v
```

Tests run against an in-memory SQLite database, not Postgres — see
[Known limitations](#known-limitations).

## Known limitations

- **Tests run against SQLite, not Postgres.** This is fast and
  dependency-free but doesn't exercise Postgres-specific behavior. A
  Postgres-backed integration test (e.g. via `docker compose` in CI) is a
  good candidate for a later polish pass.
- **No database migrations yet.** Tables are created directly via
  `Base.metadata.create_all()`. Alembic should be introduced once the
  schema starts changing across phases (Phase 2 onward), rather than
  before it's needed.
- **No authentication/authorization** on the API yet. Fine for local
  development; will need addressing before any real deployment.
- **No async processing yet.** Ticket creation is fully synchronous —
  Phase 1 deliberately stops before Redis/Celery.

## Roadmap

- **Phase 2 — AI Classification & Routing:** LangGraph orchestration,
  classification agent, confidence scoring, routing/decision logic.
- **Phase 3 — RAG Resolution:** Qdrant knowledge base, retrieval agent,
  evidence-grounded response drafting.
- **Phase 4 — Human Approval + Cloud:** Slack approval workflow, audit
  trail, AWS ECS deployment, CloudWatch observability.
- **Phase 5 — Evaluation + Load Testing:** classifier precision/recall/F1,
  RAG retrieval quality, Locust-based throughput/latency measurement.
- **Phase 6 — Production Polish:** CI/CD, architecture diagrams, expanded
  error handling and documentation.

All performance/quality numbers referenced in this project (throughput,
latency, precision/recall, etc.) will come from actual measured test runs
against this codebase — none are invented or estimated.
