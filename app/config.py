"""
Central application configuration.

All environment-driven settings live here so the rest of the app never
reads os.environ directly. This keeps configuration swappable across
phases (e.g. adding REDIS_URL, QDRANT_URL, SLACK_BOT_TOKEN later)
without touching business logic.
"""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Autonomous AI Ticket Operations Platform"
    environment: str = "development"

    # Phase 1: relational store for tickets + audit data.
    # Defaults to a local Postgres instance matching docker-compose.yml.
    database_url: str = "postgresql+psycopg2://ticketops:ticketops@localhost:5432/ticketops"
    redis_url: str = "redis://localhost:6379/0"

    # Below this confidence, route_node marks a ticket for escalation
    # instead of continuing (no auto-resolve path exists yet - Phase 3).
    classification_confidence_threshold: float = 0.6

    # If unset, the classify_ticket task falls back to the deterministic
    # HeuristicClassifier automatically - see app/agents/graph.py. This
    # keeps the project runnable/testable with zero external setup.
    openai_api_key: str | None = None
    openai_model: str = "gpt-4.1-mini"

    api_v1_prefix: str = "/api/v1"


@lru_cache
def get_settings() -> Settings:
    """Cached settings instance (avoids re-parsing env on every request)."""
    return Settings()
