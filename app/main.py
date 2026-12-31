"""
FastAPI application.

Health check endpoint + ticket router. Database tables are created
on startup (in production) via the lifespan context manager.
For tests, tables are created by the test fixtures.
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.database import Base, engine
from app.routers import tickets


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Create tables on startup (production)."""
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(
    title="Autonomous AI Ticket Operations Platform",
    description="Checkpointed ticket classification, evidence retrieval, and human-approved resolution",
    version="1.0.0",
    lifespan=lifespan,
)

# Include routers
app.include_router(tickets.router, prefix="/api/v1")


@app.get("/health")
def health():
    """Health check endpoint."""
    return {"status": "ok"}
