"""Central application configuration."""
from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Autonomous AI Ticket Operations Platform"
    environment: str = "development"

    database_url: str = "postgresql+psycopg2://ticketops:ticketops@localhost:5432/ticketops"
    redis_url: str = "redis://localhost:6379/0"

    classification_confidence_threshold: float = 0.6
    checkpoint_db_path: str = "data/ticketops-checkpoints.sqlite3"
    approval_api_token: SecretStr | None = None

    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-4.1-mini"

    # MCP client settings used by the LangGraph worker. Leaving MCP_SERVER_URL
    # unset keeps local development on the explicit simulated executor.
    mcp_server_url: str | None = None
    mcp_client_oauth_issuer: str | None = None
    mcp_client_id: str | None = None
    mcp_client_secret: SecretStr | None = None
    mcp_client_scopes: str = (
        "mcp:connect tickets:read knowledge:read cases:create diagnostics:run"
    )
    mcp_allow_insecure_http: bool = False

    # MCP resource-server settings. These identify the external IdP and the
    # resource/audience represented by tokens issued for this MCP endpoint.
    mcp_auth_issuer_url: str | None = None
    mcp_auth_jwks_url: str | None = None
    mcp_resource_server_url: str | None = None
    mcp_jwt_algorithms: str = "RS256"
    mcp_jwks_timeout_seconds: float = 5.0
    mcp_allowed_hosts: str = "mcp:8001,localhost:8001,127.0.0.1:8001,testserver"
    mcp_allowed_origins: str = "http://localhost:8001,http://127.0.0.1:8001"

    api_v1_prefix: str = "/api/v1"


@lru_cache
def get_settings() -> Settings:
    """Cached settings instance."""
    return Settings()
