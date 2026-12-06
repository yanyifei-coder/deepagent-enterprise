"""MCP connector helpers: OAuth delegation, token encryption, tool loading."""

import base64
import hashlib
from contextlib import AsyncExitStack, asynccontextmanager
from urllib.parse import urlencode, urlparse

import httpx
from fastmcp import Client
from langchain.mcp import MCPAdapter
from langchain_core.tools import BaseTool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import get_settings
from .context import Principal
from .db import McpConnector, McpGrant
from .security import decrypt_json, decrypt_secret, encrypt_json, encrypt_secret


def encrypt_token(token: str) -> str:
    return encrypt_secret(token)


def decrypt_token(token: str) -> str:
    return decrypt_secret(token)


def make_state(principal: Principal, connector_id: str, verifier: str, ttl: int = 600) -> str:
    return encrypt_json({
        "tenant_id": principal.tenant_id,
        "user_id": principal.user_id,
        "connector_id": connector_id,
        "verifier": verifier,
    }, ttl_seconds=ttl)


def read_state(state: str) -> dict:
    try:
        return decrypt_json(state)
    except ValueError as exc:
        raise ValueError("invalid oauth state") from exc


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def validate_connector_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("only remote http(s) MCP servers are allowed")
    localhost = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if localhost and not get_settings().mcp_allow_local:
        raise ValueError("localhost MCP servers are not allowed")
    return url


def _origin(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


async def discover_auth_endpoints(url: str) -> dict[str, str]:
    """Discover OAuth endpoints per MCP spec (RFC 9728 + RFC 8414).

    Tries the path-aware protected-resource metadata first (FastMCP 4.x serves
    `/.well-known/oauth-protected-resource/mcp` for an `/mcp` endpoint), then
    the origin-level one, then falls back to origin authorization-server
    metadata.
    """
    origin = _origin(url)
    url_path = urlparse(url).path
    issuer = origin
    async with httpx.AsyncClient(timeout=10) as client:
        candidates = [
            f"{origin}/.well-known/oauth-protected-resource{url_path}",
            f"{origin}/.well-known/oauth-protected-resource",
        ]
        for candidate in candidates:
            try:
                response = await client.get(
                    candidate, headers={"Accept": "application/json"}
                )
                if response.status_code == 200:
                    servers = response.json().get("authorization_servers") or []
                    if servers:
                        issuer = str(servers[0]).rstrip("/")
                        break
            except httpx.HTTPError:
                continue

        metadata: dict = {}
        for path in (
            "/.well-known/oauth-authorization-server",
            "/.well-known/openid-configuration",
        ):
            try:
                response = await client.get(f"{issuer}{path}", headers={"Accept": "application/json"})
                if response.status_code == 200:
                    metadata = response.json()
                    break
            except httpx.HTTPError:
                continue
    return {
        "issuer": issuer,
        "authorization_endpoint": metadata.get("authorization_endpoint", f"{issuer}/authorize"),
        "token_endpoint": metadata.get("token_endpoint", f"{issuer}/token"),
        "registration_endpoint": metadata.get("registration_endpoint"),
    }


def _client_id(connector: McpConnector) -> str:
    return connector.client_id_registered or get_settings().mcp_oauth_client_id


async def register_client(connector: McpConnector, endpoints: dict) -> str:
    """RFC 7591 dynamic client registration against the MCP server's AS."""
    settings = get_settings()
    document = {
        "client_name": f"agent-harness-{connector.name}",
        "redirect_uris": [settings.mcp_oauth_redirect_uri],
        "grant_types": ["authorization_code"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    if connector.scopes:
        document["scope"] = " ".join(connector.scopes)
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(
            endpoints["registration_endpoint"],
            json=document,
            headers={"Accept": "application/json"},
        )
    response.raise_for_status()
    document = response.json()
    client_id = document.get("client_id")
    if not client_id:
        raise ValueError("registration endpoint returned no client_id")
    return str(client_id)


def authorization_url(connector: McpConnector, endpoints: dict, state: str, challenge: str) -> str:
    settings = get_settings()
    params = {
        "response_type": "code",
        "client_id": _client_id(connector),
        "redirect_uri": settings.mcp_oauth_redirect_uri,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": connector.url,
    }
    if connector.scopes:
        params["scope"] = " ".join(connector.scopes)
    return f"{endpoints['authorization_endpoint']}?{urlencode(params)}"


async def exchange_code(
    connector: McpConnector, code: str, verifier: str
) -> dict:
    endpoints = await discover_auth_endpoints(connector.url)
    settings = get_settings()
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(
            endpoints["token_endpoint"],
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": settings.mcp_oauth_redirect_uri,
                "client_id": _client_id(connector),
                "code_verifier": verifier,
                "resource": connector.url,
            },
        )
    response.raise_for_status()
    return response.json()


@asynccontextmanager
async def connector_tools(principal: Principal, db: AsyncSession):
    """Yield prefixed MCP tools and the set of names requiring approval.

    Only remote HTTP connectors are supported; no stdio subprocess is ever
    started in the harness process.
    """
    result = await db.execute(
        select(McpConnector).where(
            McpConnector.tenant_id == principal.tenant_id, McpConnector.enabled.is_(True)
        )
    )
    connectors = list(result.scalars())
    tools: list[BaseTool] = []
    risky: set[str] = set()

    async with AsyncExitStack() as stack:
        for connector in connectors:
            grant = None
            if connector.auth_mode != "none":
                grant = await db.execute(
                    select(McpGrant).where(
                        McpGrant.tenant_id == principal.tenant_id,
                        McpGrant.user_id == principal.user_id,
                        McpGrant.connector_id == connector.id,
                    )
                )
                grant = grant.scalar_one_or_none()
                if grant is None:
                    continue
            auth = decrypt_token(grant.access_token) if grant else None
            client = Client(connector.url, auth=auth)
            adapter = MCPAdapter(client)
            await stack.enter_async_context(adapter)
            for tool in await adapter.list_tools():
                if connector.tool_allowlist and tool.name not in connector.tool_allowlist:
                    continue
                name = f"{connector.name}_{tool.name}"
                tools.append(tool.model_copy(update={"name": name}))
                if tool.name in (connector.risk_tools or []):
                    risky.add(name)
        yield tools, risky
