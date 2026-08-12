"""
SQLAlchemy engine and session setup.

Uses the DATABASE_URL from config (defaults to Postgres,
can be overridden to SQLite for testing / local iteration).
"""
from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker

from app.config import get_settings

settings = get_settings()

# For SQLite, disable thread checks for in-memory databases (used in tests)
engine_kwargs = {}
if "sqlite" in settings.database_url.lower():
    engine_kwargs["connect_args"] = {"check_same_thread": False}
    engine_kwargs["poolclass"] = None  # Disable pooling for in-memory SQLite

engine = create_engine(settings.database_url, **engine_kwargs)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    """Dependency for FastAPI routes to inject a DB session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
