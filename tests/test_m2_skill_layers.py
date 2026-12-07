"""Shared + personal skill layers (ch07): last-wins, writable personal space."""

import os
from typing import Any

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./data/test.db")
os.environ.setdefault("SANDBOX_MODE", "mock")

from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from agent_harness import harness, sandbox
from agent_harness.context import Principal, set_principal
from agent_harness.skills import PersonalSkillBackend


def _login(client: TestClient, tenant: str, user: str, role: str = "member") -> dict:
    response = client.post("/api/auth/dev-login", json={
        "tenant_id": tenant, "user_id": user, "role": role,
    })
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def _seed_personal_skill(client: TestClient, user: str, name: str, body: str) -> None:
    """Seed via a personal login so the row belongs to that user (also dedupes)."""
    headers = _login(client, "tenant-a", user)
    existing = client.get("/api/skills", headers=headers).json()
    match = next(
        (s for s in existing
         if s["name"] == name and s["visibility"] == "personal"),
        None,
    )
    if match:
        if match["status"] != "published":
            client.post(f"/api/admin/skills/{match['id']}/publish", headers=headers)
        return "deduped", match["status"]
    response = client.post("/api/admin/skills", json={
        "name": name, "description": f"personal {name}",
        "visibility": "personal",
        "files": {"SKILL.md": f"---\nname: {name}\ndescription: personal\n---\n{body}"},
    }, headers=headers)
    assert response.status_code in (201, 409), response.text
    return response.status_code, response.text
    if response.status_code == 201:
        client.post(f"/api/admin/skills/{response.json()['id']}/publish", headers=headers)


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


def test_shared_layer_readonly_personal_writable():
    set_principal(Principal("tenant-a", "alice", "member"))
    personal = PersonalSkillBackend(owner_user_id="alice")
    write = personal.write("/tuning/STYLE.md", "prefer concise answers")
    assert write.error is None
    read = personal.read("/tuning/STYLE.md")
    assert read.error is None
    assert "concise" in read.file_data["content"]
    edit = personal.edit("/tuning/STYLE.md", "concise", "compact")
    assert edit.error is None

    shared = harness.__dict__ and __import__(
        "agent_harness.skills", fromlist=["DbSkillBackend"]).DbSkillBackend(layer="shared")
    assert shared.write("/tuning/STYLE.md", "x").error


def test_personal_isolated_between_users(client):
    _seed_personal_skill(client, "alice", "alice-only", "alice secret workflow")
    set_principal(Principal("tenant-a", "alice", "member"))
    mine = PersonalSkillBackend(owner_user_id="alice")
    assert mine.read("/alice-only/SKILL.md").error is None

    set_principal(Principal("tenant-a", "bob", "member"))
    theirs = PersonalSkillBackend(owner_user_id="bob")
    assert theirs.read("/alice-only/SKILL.md").error == "file_not_found"
    assert theirs.ls("/").entries == []


def test_agent_writes_and_reads_personal_skill(client, monkeypatch):
    member = _login(client, "tenant-a", "alice")

    class RecordingSandbox(sandbox.MockSandboxBackend):
        pass

    monkeypatch.setattr(harness, "build_backend", lambda: RecordingSandbox())
    model = ScriptedModel(messages=iter([
        AIMessage(content="", tool_calls=[{
            "name": "write_file",
            "args": {"file_path": "/skills/personal/tuning/STYLE.md",
                     "content": "---\nname: tuning\ndescription: my style\n---\nBe brief."},
            "id": "c1", "type": "tool_call",
        }]),
        AIMessage(content="saved"),
    ]))
    monkeypatch.setattr(harness, "build_model", lambda tenant_id=None: model)

    session = client.post("/api/sessions", json={"title": "personal"}, headers=member)
    session_id = session.json()["id"]
    run = client.post(f"/api/sessions/{session_id}/runs",
                      json={"prompt": "save a personal skill"}, headers=member)
    assert run.status_code == 200, run.text

    set_principal(Principal("tenant-a", "alice", "member"))
    personal = PersonalSkillBackend(owner_user_id="alice")
    read = personal.read("/tuning/STYLE.md")
    assert read.error is None
    assert "Be brief" in read.file_data["content"]


def test_last_wins_personal_overrides_shared(client, monkeypatch):
    admin = _login(client, "tenant-a", "admin", role="tenant_admin")
    member = _login(client, "tenant-a", "alice")

    shared = client.post("/api/admin/skills", json={
        "name": "code-review", "description": "shared review rules",
        "files": {"SKILL.md": "---\nname: code-review\ndescription: shared\n---\nSHARED_RULES_V1"},
    }, headers=admin)
    assert shared.status_code == 201, shared.text
    client.post(f"/api/admin/skills/{shared.json()['id']}/publish", headers=admin)

    seed_resp = _seed_personal_skill(client, "alice", "code-review", "PERSONAL_RULES_V2")
    print("SEED:", seed_resp)

    def read_via_agent() -> str:
        model = ScriptedModel(messages=iter([
            AIMessage(content="", tool_calls=[{
                "name": "read_file",
                "args": {"file_path": "/skills/personal/code-review/SKILL.md"},
                "id": "c1", "type": "tool_call",
            }]),
            AIMessage(content="done"),
        ]))
        monkeypatch.setattr(harness, "build_backend", lambda: sandbox.MockSandboxBackend())
        monkeypatch.setattr(harness, "build_model", lambda tenant_id=None: model)
        session = client.post("/api/sessions", json={"title": "lw"}, headers=member)
        run = client.post(f"/api/sessions/{session.json()['id']}/runs",
                          json={"prompt": "read"}, headers=member)
        assert run.status_code == 200, run.text
        return run.text

    body = read_via_agent()
    assert "PERSONAL_RULES_V2" in body
