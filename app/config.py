"""Central application configuration."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Autonomous AI Ticket Operations Platform"
    environment: str = "development"

    database_url: str = "postgresql+psycopg2://ticketops:ticketops@localhost:5432/ticketops"
    redis_url: str = "redis://localhost:6379/0"

    classification_confidence_threshold: float = 0.6

    # SQLite is used for local development and tests. PostgreSQL deployments
    # persist LangGraph checkpoints in the configured PostgreSQL database.
    checkpoint_db_path: str = "data/ticketops-checkpoints.sqlite3"

    # The approval API is disabled until a non-empty token is configured.
    approval_api_token: str | None = None

    openai_api_key: str | None = None
    openai_model: str = "gpt-4.1-mini"

    api_v1_prefix: str = "/api/v1"


@lru_cache
def get_settings() -> Settings:
    """Cached settings instance."""
    return Settings()
