from fastapi import FastAPI

from app.config import get_settings
from app.database import Base, engine
from app.routers import tickets

settings = get_settings()

app = FastAPI(title=settings.app_name)

app.include_router(tickets.router, prefix=settings.api_v1_prefix)


@app.on_event("startup")
def on_startup() -> None:
    # Phase 1: create tables directly. Once the schema starts changing
    # across phases (adding audit_log, feedback tables etc.) this
    # should be replaced with Alembic migrations instead.
    Base.metadata.create_all(bind=engine)


@app.get("/health")
def health():
    return {"status": "ok", "service": settings.app_name}
