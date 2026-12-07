from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite+aiosqlite:///./data/harness.db"
    auth_secret: str = "dev-only-change-me"
    model: str = "openai:gpt-5.5"
    openai_api_key: str = ""  # via env OPENAI_API_KEY
    openai_base_url: str = ""  # via env OPENAI_BASE_URL (OpenAI-compatible endpoints)
    sandbox_mode: str = "mock"  # mock | e2b
    e2b_domain: str | None = None
    mcp_oauth_client_id: str = "harness"
    mcp_oauth_redirect_uri: str = "http://localhost:8000/api/mcp/oauth/callback"
    web_origin: str = "http://localhost:3000"  # OAuth 回调完成后的前端跳转地址
    auth_mode: str = "dev"  # dev | oidc
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_scopes: str = "openid profile email"
    oidc_tenant_id: str = "tenant-a"
    oidc_user_claim: str = "preferred_username"
    oidc_role_claim: str = "groups"
    oidc_role_mapping: str = "{}"  # JSON: {"<idp group>": "<harness role>"}
    mcp_allow_local: bool = False  # dev-only: allow localhost MCP servers
    docker_sandbox_image: str = "python:3.13-slim"



@lru_cache
def get_settings() -> Settings:
    return Settings()
