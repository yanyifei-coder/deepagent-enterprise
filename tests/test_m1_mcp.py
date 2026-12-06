import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import unquote

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./data/test.db")
os.environ.setdefault("SANDBOX_MODE", "mock")

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from sqlalchemy import select

from agent_harness import harness, sandbox, service
from agent_harness.app import app
from agent_harness.db import McpGrant, SyncSessionFactory
from agent_harness.mcp import decrypt_token


@tool
def charge_card(amount: int) -> str:
    """Charge a card."""
    return f"charged {amount}"


class ScriptedModel(BaseChatModel):
    messages: Any

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=next(self.messages))])

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        return self._generate(messages, stop, run_manager, **kwargs)


def login(client: TestClient, tenant: str, user: str, role: str = "member") -> dict:
    response = client.post("/api/auth/dev-login", json={
        "tenant_id": tenant, "user_id": user, "role": role,
    })
    return {"Authorization": f"Bearer {response.json()['token']}"}


def create_connector(client: TestClient, headers: dict, *, name: str = "billing") -> str:
    response = client.post("/api/admin/mcp/connectors", json={
        "name": name,
        "url": "https://mcp.example.com/mcp",
        "auth_mode": "oauth",
        "scopes": ["read"],
        "tool_allowlist": ["charge_card"],
        "risk_tools": ["charge_card"],
    }, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture()
def client():
    Path("data").mkdir(exist_ok=True)
    Path("data/test.db").unlink(missing_ok=True)
    with TestClient(app) as test_client:
        yield test_client


def test_connector_registry_is_tenant_scoped(client):
    admin_a = login(client, "tenant-a", "admin", role="tenant_admin")
    admin_b = login(client, "tenant-b", "admin", role="tenant_admin")
    connector_id = create_connector(client, admin_a)

    assert [c["id"] for c in client.get("/api/admin/mcp/connectors", headers=admin_a).json()] == [connector_id]
    assert client.get("/api/admin/mcp/connectors", headers=admin_b).json() == []

    bad = client.post("/api/admin/mcp/connectors", json={
        "name": "local", "url": "http://localhost:8000/mcp", "auth_mode": "none",
    }, headers=admin_a)
    assert bad.status_code == 400

    member = login(client, "tenant-a", "alice")
    listing = client.get("/api/mcp/connectors", headers=member).json()
    assert listing[0]["connected"] is False
    assert client.get("/api/mcp/connectors", headers=admin_b).json() == []


def test_oauth_authorize_callback_and_encrypted_storage(client, monkeypatch):
    admin = login(client, "tenant-a", "admin", role="tenant_admin")
    member = login(client, "tenant-a", "alice")
    connector_id = create_connector(client, admin)

    async def fake_discovery(url):
        return {
            "issuer": "https://idp.example.com",
            "authorization_endpoint": "https://idp.example.com/authorize",
            "token_endpoint": "https://idp.example.com/token",
        }

    async def fake_exchange(connector, code, verifier):
        assert code == "auth-code"
        assert len(verifier) > 40
        return {"access_token": "secret-token", "refresh_token": "refresh", "expires_in": 3600}

    monkeypatch.setattr("agent_harness.app.mcp_helpers.discover_auth_endpoints", fake_discovery)
    monkeypatch.setattr("agent_harness.app.mcp_helpers.exchange_code", fake_exchange)

    started = client.post(
        f"/api/mcp/connectors/{connector_id}/authorize", headers=member
    )
    assert started.status_code == 200, started.text
    authorize_url = started.json()["authorize_url"]
    assert "code_challenge_method=S256" in authorize_url
    assert "code_challenge=" in authorize_url
    state = unquote(authorize_url.split("state=")[1].split("&")[0])

    callback = client.get("/api/mcp/oauth/callback", params={"code": "auth-code", "state": state})
    assert callback.status_code == 200, callback.text
    assert callback.json()["connector_id"] == connector_id

    with SyncSessionFactory() as db:
        grant = db.execute(select(McpGrant)).scalar_one()
        assert grant.access_token != "secret-token"
        assert decrypt_token(grant.access_token) == "secret-token"
        assert grant.tenant_id == "tenant-a" and grant.user_id == "alice"

    listing = client.get("/api/mcp/connectors", headers=member).json()
    assert listing[0]["connected"] is True

    tampered = client.get("/api/mcp/oauth/callback", params={"code": "x", "state": "bad-state"})
    assert tampered.status_code == 400


def test_prefixed_tool_requires_approval_and_executes(client, monkeypatch):
    @asynccontextmanager
    async def fake_tools(principal, db):
        renamed = charge_card.model_copy(update={"name": "billing_charge_card"})
        yield [renamed], {"billing_charge_card"}

    monkeypatch.setattr(service, "connector_tools", fake_tools)
    monkeypatch.setattr(harness, "build_backend", lambda: sandbox.MockSandboxBackend())
    model = ScriptedModel(messages=iter([
        AIMessage(content="", tool_calls=[{
            "name": "billing_charge_card", "args": {"amount": 42},
            "id": "m1", "type": "tool_call",
        }]),
        AIMessage(content="done"),
    ]))
    monkeypatch.setattr(harness, "build_model", lambda: model)

    member = login(client, "tenant-a", "alice")
    session_id = client.post("/api/sessions", json={"title": "mcp"}, headers=member).json()["id"]
    body = client.post(
        f"/api/sessions/{session_id}/runs", json={"prompt": "charge 42"}, headers=member
    ).text
    assert "approval.requested" in body

    approvals = client.get("/api/approvals", headers=member).json()
    assert len(approvals) == 1
    approve = client.post(
        f"/api/approvals/{approvals[0]['id']}/decide",
        json={"decision": "approve"}, headers=member,
    )
    assert approve.status_code == 200, approve.text
    assert approve.json()["text"] == "done"
    assert "charged 42" in str(approve.json()["tool_outputs"])

    audit = client.get(f"/api/sessions/{session_id}/audit", headers=member).json()
    assert any(e["event_type"] == "approval.decided" for e in audit)
