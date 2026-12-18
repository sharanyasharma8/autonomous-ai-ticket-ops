# Autonomous AI Ticket Operations Platform

A backend system that ingests support/operations tickets and, eventually,
autonomously classifies, routes, and resolves them using retrieval-augmented
generation with human-in-the-loop approval for low-confidence decisions.

This repository is built incrementally and documented honestly: this
README only describes functionality that currently exists. Planned
functionality is listed separately under Roadmap (Link: https://github.com/sharanyasharma8/autonomous-ai-ticket-ops/blob/main/README.md#roadmap) and is not
implemented yet.

## Current status: Phase 1 backend + async intake + classification/routing (Phase 2)

Implemented so far:

- FastAPI application with a `/health` endpoint
- PostgreSQL-backed `Ticket` model (SQLAlchemy 2.0)
- CRUD API for tickets: create, list (with status filter + pagination),
  get by id, partial update
- Pydantic v2 request/response schemas, separate from the ORM model
- Celery worker + Redis broker: ticket creation enqueues an intake task
  (`process_new_ticket`) that moves a ticket from `open` to
  `in_progress` off the request path, using its own DB session
- A LangGraph classify → route pipeline (`app/agents/graph.py`), run by
  a chained `classify_ticket` task: classifies the ticket, and escalates
  it if confidence is below a configurable threshold
- Two classifier implementations behind one interface:
  `HeuristicClassifier` (deterministic keyword matching, no external
  dependency) and `OpenAIClassifier` (real LLM classification). The
  pipeline uses whichever is configured — `OpenAIClassifier`
  automatically if `OPENAI_API_KEY` is set, `HeuristicClassifier`
  otherwise. See Known limitations (Link: https://github.com/sharanyasharma8/autonomous-ai-ticket-ops/blob/main/README.md#known-limitations) for what is and
  isn't verified about the OpenAI path.
- pytest test suite (41 tests) covering the API, the async tasks (Celery
  eager mode, no broker needed), both classifiers (the OpenAI one tested
  via an injected fake client — no network/API key needed to test it),
  the classifier-selection logic, and the LangGraph pipeline
- Docker Compose setup for local Postgres + Redis + the API + a worker

Not yet implemented (see Roadmap (Link: https://github.com/sharanyasharma8/autonomous-ai-ticket-ops/blob/main/README.md#roadmap)): RAG retrieval,
evidence-based response drafting, Slack approval workflow, cloud
deployment, evaluation harness, load testing.

## Tech stack (current)

- Python 3.12
- FastAPI
- SQLAlchemy 2.0
- PostgreSQL 16
- Redis 7 + Celery
- LangGraph
- OpenAI API (optional — falls back to a heuristic classifier if unset)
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
  schemas.py       Pydantic request/response schemas
  crud.py          Data-access functions used by routes (and, later,
                   by Celery workers / LangGraph nodes)
  celery_app.py    Celery application instance (broker/backend = Redis)
  tasks.py         Celery tasks: process_new_ticket, classify_ticket
  agents/
    classifier.py  Classifier protocol, VALID_CATEGORIES, HeuristicClassifier
    openai_classifier.py  OpenAIClassifier (real LLM classification)
    graph.py       LangGraph classify -> route pipeline, default_classifier()
  routers/
    tickets.py     Ticket CRUD endpoints; enqueues process_new_ticket
tests/
  conftest.py      In-memory SQLite fixtures, Celery eager mode,
                   TestClient with get_db override
  test_tickets.py  API test suite
  test_tasks.py    Async task test suite (including classify_ticket)
  test_classifier.py  HeuristicClassifier test suite
  test_openai_classifier.py  OpenAIClassifier test suite (fake client)
  test_classifier_selection.py  default_classifier() factory test suite
  test_graph.py    LangGraph pipeline test suite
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

## Running the worker (Docker Compose starts this automatically)

```bash
celery -A app.celery_app worker --loglevel=info
```

Requires `REDIS_URL` (and `DATABASE_URL`) to be set — see `.env.example`.

## Running tests

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -v
```

Tests run against an in-memory SQLite database, not Postgres, and Celery
tasks run in eager mode (synchronously, in-process, no Redis required) —
see Known limitations (Link: https://github.com/sharanyasharma8/autonomous-ai-ticket-ops/blob/main/README.md#known-limitations).

## Known limitations

- Tests run against SQLite, not Postgres. This is fast and
  dependency-free but doesn't exercise Postgres-specific behavior. A
  Postgres-backed integration test (e.g. via `docker compose` in CI) is a
  good candidate for a later polish pass.
- No database migrations yet. Tables are created directly via
  `Base.metadata.create_all()`. Alembic should be introduced once the
  schema starts changing across phases (Phase 2 onward), rather than
  before it's needed.
- No authentication/authorization on the API yet. Fine for local
  development; will need addressing before any real deployment.
- `OpenAIClassifier`'s network path is unverified. Its prompt
  construction, response parsing, category validation, and
  failure-handling are unit tested against an injected fake client
  (`tests/test_openai_classifier.py`) — but no test here makes a real
  call to OpenAI's API. Set `OPENAI_API_KEY` and manually verify a
  ticket actually gets classified sensibly before relying on this in
  anything real.
- No retry/dead-letter handling for the async tasks yet. If a
  worker fails mid-task, the ticket simply stays in its last committed
  state — there's no automatic reprocessing.
- The LangGraph pipeline is linear (classify → route → end). There's
  no branch to a retrieval/resolution node because that agent doesn't
  exist yet (Phase 3).
- Celery eager-mode tests share a single in-memory SQLite connection
  (via `StaticPool`) across the API's session and each task's own
  session. This is correct for sequential, single-threaded test
  execution but is a SQLite testing artifact, not how Postgres sessions
  will behave in production.

## Roadmap

- Phase 3 — RAG Resolution: Qdrant knowledge base, retrieval agent,
  evidence-grounded response drafting.
- Phase 4 — Human Approval + Cloud: Slack approval workflow, audit
  trail, AWS ECS deployment, CloudWatch observability.
- Phase 5 — Evaluation + Load Testing: classifier precision/recall/F1,
  RAG retrieval quality, Locust-based throughput/latency measurement.
- Phase 6 — Production Polish: CI/CD, architecture diagrams, expanded
  error handling and documentation.

All performance/quality numbers referenced in this project (throughput,
latency, precision/recall, etc.) will come from actual measured test runs
against this codebase — none are invented or estimated.
