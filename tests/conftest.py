"""Test fixtures for an isolated SQLite database and checkpoint store."""
import os
import sys
import tempfile

db_fd, db_path = tempfile.mkstemp(suffix=".db")
os.close(db_fd)
checkpoint_path = f"{db_path}.checkpoints.sqlite3"
os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
os.environ["CHECKPOINT_DB_PATH"] = checkpoint_path
os.environ["APPROVAL_API_TOKEN"] = "test-approval-token"

for module in list(sys.modules.keys()):
    if module.startswith("app"):
        del sys.modules[module]

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.celery_app import celery_app  # noqa: E402
from app.database import Base, SessionLocal, engine, get_db  # noqa: E402
from app.main import app  # noqa: E402

celery_app.conf.update(task_always_eager=True, task_eager_propagates=True)
Base.metadata.create_all(bind=engine)


@pytest.fixture()
def db_session():
    """Provide a clean database session for each test."""
    connection = engine.connect()
    transaction = connection.begin()
    for table in reversed(Base.metadata.sorted_tables):
        connection.execute(table.delete())
    transaction.commit()
    connection.close()

    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client(db_session):
    """Provide a TestClient with the test database session."""

    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="session", autouse=True)
def cleanup_db():
    """Remove temporary SQLAlchemy and LangGraph SQLite files after the suite."""
    yield
    app.dependency_overrides.clear()
    for path in (db_path, checkpoint_path, f"{checkpoint_path}-wal", f"{checkpoint_path}-shm"):
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
