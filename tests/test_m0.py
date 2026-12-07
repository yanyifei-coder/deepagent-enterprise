import os
from typing import Any

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./data/test.db")
os.environ.setdefault("SANDBOX_MODE", "mock")

import subprocess

from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from agent_harness import harness, sandbox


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


def tool_call(command: str, call_id: str = "c1") -> AIMessage:
    return AIMessage(content="", tool_calls=[{
        "name": "execute", "args": {"command": command},
        "id": call_id, "type": "tool_call",
    }])


def login(client: TestClient, tenant: str, user: str, role: str = "member") -> dict:
    response = client.post("/api/auth/dev-login", json={
        "tenant_id": tenant, "user_id": user, "role": role,
    })
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def create_session(client: TestClient, headers: dict) -> str:
    response = client.post("/api/sessions", json={"title": "M0"}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def run_sse(client: TestClient, session_id: str, prompt: str, headers: dict) -> str:
    response = client.post(
        f"/api/sessions/{session_id}/runs", json={"prompt": prompt}, headers=headers
    )
    assert response.status_code == 200, response.text
    return response.text


def test_harness_never_starts_local_subprocess(client, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("harness tried to execute a local process")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)

    backend = sandbox.MockSandboxBackend()
    monkeypatch.setattr(harness, "build_backend", lambda: backend)
    model = ScriptedModel(messages=iter([
        tool_call("python script.py"), AIMessage(content="finished"),
    ]))
    monkeypatch.setattr(harness, "build_model", lambda tenant_id=None: model)

    headers = login(client, "tenant-a", "alice")
    session_id = create_session(client, headers)
    body = run_sse(client, session_id, "run the script", headers)

    assert "run.completed" in body
    assert "hello from sandbox" in body
    assert backend.calls == ["python script.py"]


def test_dangerous_command_requires_approval_and_is_audited(client, monkeypatch):
    backend = sandbox.MockSandboxBackend()
    monkeypatch.setattr(harness, "build_backend", lambda: backend)
    model = ScriptedModel(messages=iter([
        tool_call("rm -rf /tmp/demo"), AIMessage(content="cleaned"),
    ]))
    monkeypatch.setattr(harness, "build_model", lambda tenant_id=None: model)

    headers = login(client, "tenant-a", "alice", role="tenant_admin")
    session_id = create_session(client, headers)
    body = run_sse(client, session_id, "clean temp files", headers)

    assert "approval.requested" in body
    assert backend.calls == []
    approvals = client.get("/api/approvals", headers=headers).json()
    assert len(approvals) == 1

    decision = client.post(
        f"/api/approvals/{approvals[0]['id']}/decide",
        json={"decision": "approve"}, headers=headers,
    )
    assert decision.status_code == 200, decision.text
    assert decision.json()["text"] == "cleaned"
    assert backend.calls == ["rm -rf /tmp/demo"]

    audit = client.get(f"/api/sessions/{session_id}/audit", headers=headers).json()
    kinds = [entry["event_type"] for entry in audit]
    assert "approval.requested" in kinds
    assert "approval.decided" in kinds
    assert "tool.call" in kinds


def test_tenant_isolation(client, monkeypatch):
    monkeypatch.setattr(harness, "build_backend", lambda: sandbox.MockSandboxBackend())
    monkeypatch.setattr(harness, "build_model", lambda tenant_id=None: ScriptedModel(messages=iter([
        AIMessage(content="nothing to do"),
    ])))

    alice = login(client, "tenant-a", "alice")
    bob = login(client, "tenant-b", "bob")
    session_id = create_session(client, alice)
    run_sse(client, session_id, "hello", alice)

    assert client.get(f"/api/sessions/{session_id}/audit", headers=bob).json() == []
    assert client.get("/api/approvals", headers=bob).json() == []

    admin = login(client, "tenant-a", "admin", role="tenant_admin")
    audit = client.get("/api/admin/audit", headers=admin).json()
    assert {entry["tenant_id"] for entry in audit} == {"tenant-a"}


def test_admin_route_requires_role(client):
    member = login(client, "tenant-a", "alice")
    admin = login(client, "tenant-a", "admin", role="tenant_admin")
    assert client.get("/api/admin/audit", headers=member).status_code == 403
    assert client.get("/api/admin/audit", headers=admin).status_code == 200


def test_denied_command_is_blocked(client, monkeypatch):
    backend = sandbox.MockSandboxBackend()
    monkeypatch.setattr(harness, "build_backend", lambda: backend)
    model = ScriptedModel(messages=iter([
        tool_call("cat .env"), AIMessage(content="blocked"),
    ]))
    monkeypatch.setattr(harness, "build_model", lambda tenant_id=None: model)

    headers = login(client, "tenant-a", "alice")
    session_id = create_session(client, headers)
    body = run_sse(client, session_id, "read secrets", headers)

    assert "run.completed" in body
    assert backend.calls == []
    assert client.get("/api/approvals", headers=headers).json() == []


def test_messages_persist_and_replay(client, monkeypatch):
    member = client.post("/api/auth/dev-login", json={
        "tenant_id": "tenant-a", "user_id": "alice", "role": "member"})
    member_headers = {"Authorization": f"Bearer {member.json()['token']}"}

    class ScriptedModel(BaseChatModel):
        messages: Any

        @property
        def _llm_type(self):
            return "scripted"

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            return ChatResult(generations=[ChatGeneration(message=next(self.messages))])

        async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
            return self._generate(messages, stop, run_manager, **kwargs)

    model = ScriptedModel(messages=iter([
        AIMessage(content="", tool_calls=[{"name": "execute", "args": {"command": "ls"}, "id": "c1", "type": "tool_call"}]),
        AIMessage(content="all done"),
    ]))
    monkeypatch.setattr(harness, "build_backend", lambda: sandbox.MockSandboxBackend())
    monkeypatch.setattr(harness, "build_model", lambda tenant_id=None: model)

    session_id = client.post("/api/sessions", json={"title": "history"}, headers=member_headers).json()["id"]
    run = client.post(f"/api/sessions/{session_id}/runs", json={"prompt": "list files"}, headers=member_headers)
    assert run.status_code == 200

    replay = client.get(f"/api/sessions/{session_id}/messages", headers=member_headers)
    assert replay.status_code == 200, replay.text
    roles = [m["role"] for m in replay.json()]
    assert roles == ["user", "tool", "assistant"]
    assert replay.json()[0]["content"] == "list files"
    assert "mock sandbox executed: ls" in replay.json()[1]["content"]
    assert replay.json()[2]["content"] == "all done"

    other = client.post("/api/auth/dev-login", json={
        "tenant_id": "tenant-b", "user_id": "bob", "role": "member"})
    other_headers = {"Authorization": f"Bearer {other.json()['token']}"}
    assert client.get(f"/api/sessions/{session_id}/messages", headers=other_headers).status_code == 404
