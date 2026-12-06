from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite+aiosqlite:///./data/harness.db"
    auth_secret: str = "dev-only-change-me"
    model: str = "openai:gpt-5.5"
    sandbox_mode: str = "mock"  # mock | e2b
    e2b_domain: str | None = None
    mcp_oauth_client_id: str = "harness"
    mcp_oauth_redirect_uri: str = "http://localhost:8000/api/mcp/oauth/callback"


@lru_cache
def get_settings() -> Settings:
    return Settings()
