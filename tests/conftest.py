"""
Test fixtures.

DATABASE_URL is overridden to file-based SQLite before app modules
are imported. Each test gets a fresh database that's cleaned up after.
"""
import os
import sys
import tempfile

# Create a temporary database file for tests
db_fd, db_path = tempfile.mkstemp(suffix=".db")
os.close(db_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"

# Clear any cached modules so they reimport with the new environment variable
for module in list(sys.modules.keys()):
    if module.startswith("app"):
        del sys.modules[module]

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.celery_app import celery_app  # noqa: E402
from app.database import Base, engine, get_db, SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

# Eager mode runs tasks synchronously in-process with no broker
celery_app.conf.update(task_always_eager=True, task_eager_propagates=True)

# Create all tables once before tests run
Base.metadata.create_all(bind=engine)


@pytest.fixture()
def db_session():
    """Provide a clean database session for each test."""
    # Clear all data before the test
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
    """Clean up the temporary database file after all tests."""
    yield
    try:
        os.unlink(db_path)
    except Exception:
        pass
    app.dependency_overrides.clear()
