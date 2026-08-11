"""
SQLAlchemy engine/session wiring.

Kept deliberately thin: one engine, one sessionmaker, one FastAPI
dependency. Later phases (Celery workers, evaluation scripts) can
import `SessionLocal` directly without depending on FastAPI at all.
"""
from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import get_settings

settings = get_settings()

# `pool_pre_ping` guards against stale connections after DB restarts /
# idle timeouts - cheap insurance for a service that will eventually
# run long-lived in ECS.
#
# SQLite needs different connect args (and a StaticPool for the
# in-memory case used by the test suite) - Postgres does not.
if settings.database_url.startswith("sqlite"):
    engine = create_engine(
        settings.database_url,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
else:
    engine = create_engine(settings.database_url, pool_pre_ping=True)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    """Shared declarative base for all ORM models."""


def get_db() -> Generator:
    """FastAPI dependency that yields a request-scoped DB session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
