"""Checkpoint storage selection for local and deployed ticket workers."""
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy.engine import make_url

from app.config import Settings, get_settings


@contextmanager
def open_checkpointer(settings: Settings | None = None) -> Iterator[object]:
    """Open a persistent checkpointer for the configured application database.

    Local SQLite development and tests use a separate SQLite checkpoint
    database. PostgreSQL deployments store graph checkpoints in PostgreSQL,
    alongside (but in LangGraph-managed tables separate from) ticket data.
    """
    active_settings = settings or get_settings()
    database_url = active_settings.database_url

    if database_url.lower().startswith("sqlite"):
        checkpoint_path = Path(active_settings.checkpoint_db_path)
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)

        from langgraph.checkpoint.sqlite import SqliteSaver

        with SqliteSaver.from_conn_string(str(checkpoint_path)) as checkpointer:
            yield checkpointer
        return

    from langgraph.checkpoint.postgres import PostgresSaver

    postgres_url = make_url(database_url).set(drivername="postgresql")
    connection_string = postgres_url.render_as_string(hide_password=False)
    with PostgresSaver.from_conn_string(connection_string) as checkpointer:
        checkpointer.setup()
        yield checkpointer


@contextmanager
def open_ticket_graph(settings: Settings | None = None):
    """Yield a graph whose checkpointer remains open for the full invocation."""
    from app.agents.graph import build_graph

    active_settings = settings or get_settings()
    with open_checkpointer(active_settings) as checkpointer:
        yield build_graph(
            checkpointer=checkpointer,
            settings_override=active_settings,
        )
