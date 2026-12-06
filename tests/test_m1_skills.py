import os
from pathlib import Path
from typing import Any

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./data/test.db")
os.environ.setdefault("SANDBOX_MODE", "mock")

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from agent_harness import harness, sandbox
from agent_harness.app import app
from agent_harness.context import Principal, set_principal
from agent_harness.skills import DbSkillBackend

SKILL_MD = """---
name: demo-skill
description: Use this skill for demo tasks
---
Demo instructions: call the helper script.
"""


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


def tool_call(name: str, args: dict, call_id: str = "c1") -> AIMessage:
    return AIMessage(content="", tool_calls=[{
        "name": name, "args": args, "id": call_id, "type": "tool_call",
    }])


def login(client: TestClient, tenant: str, user: str, role: str = "member") -> dict:
    response = client.post("/api/auth/dev-login", json={
        "tenant_id": tenant, "user_id": user, "role": role,
    })
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def create_skill(client: TestClient, headers: dict, name: str = "demo-skill") -> str:
    response = client.post("/api/admin/skills", json={
        "name": name,
        "description": "Demo skill",
        "files": {"SKILL.md": SKILL_MD, "scripts/run.py": "print('hi')\n"},
    }, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def read_skill_via_agent(client: TestClient, session_id: str, headers: dict, monkeypatch) -> str:
    model = ScriptedModel(messages=iter([
        tool_call("read_file", {"file_path": "/skills/tenant/demo-skill/SKILL.md"}),
        AIMessage(content="done"),
    ]))
    monkeypatch.setattr(harness, "build_backend", lambda: sandbox.MockSandboxBackend())
    monkeypatch.setattr(harness, "build_model", lambda: model)
    response = client.post(
        f"/api/sessions/{session_id}/runs",
        json={"prompt": "read the skill"}, headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.text


@pytest.fixture()
def client():
    Path("data").mkdir(exist_ok=True)
    Path("data/test.db").unlink(missing_ok=True)
    with TestClient(app) as test_client:
        yield test_client


def test_skill_publish_flow_controls_agent_visibility(client, monkeypatch):
    admin = login(client, "tenant-a", "admin", role="tenant_admin")
    member = login(client, "tenant-a", "alice")
    package_id = create_skill(client, admin)

    session = client.post("/api/sessions", json={"title": "skills"}, headers=member)
    session_id = session.json()["id"]

    draft_body = read_skill_via_agent(client, session_id, member, monkeypatch)
    assert "Demo instructions" not in draft_body

    published = client.post(f"/api/admin/skills/{package_id}/publish", headers=admin)
    assert published.status_code == 200, published.text
    assert published.json()["version"] == 1

    published_body = read_skill_via_agent(client, session_id, member, monkeypatch)
    assert "Demo instructions" in published_body

    detail = client.get(f"/api/admin/skills/{package_id}", headers=admin).json()
    assert set(detail["files"]) == {"SKILL.md", "scripts/run.py"}
    assert detail["status"] == "published"

    unpublish = client.post(f"/api/admin/skills/{package_id}/unpublish", headers=admin)
    assert unpublish.status_code == 200
    assert read_skill_via_agent(client, session_id, member, monkeypatch).find("Demo instructions") == -1


def test_skill_backend_is_tenant_scoped_and_read_only(client):
    admin = login(client, "tenant-a", "admin", role="tenant_admin")
    package_id = create_skill(client, admin)
    client.post(f"/api/admin/skills/{package_id}/publish", headers=admin)

    set_principal(Principal("tenant-a", "alice", "member"))
    own = DbSkillBackend()
    assert [entry["path"] for entry in own.ls("/tenant/").entries] == ["/tenant/demo-skill"]
    assert "Demo instructions" in own.read("/tenant/demo-skill/SKILL.md").file_data["content"]

    set_principal(Principal("tenant-b", "bob", "member"))
    other = DbSkillBackend()
    assert other.ls("/tenant/").entries == []
    assert other.read("/tenant/demo-skill/SKILL.md").error == "file_not_found"
    assert other.write("/tenant/demo-skill/SKILL.md", "tampered").error

    detail = client.get(f"/api/admin/skills/{package_id}", headers=admin).json()
    assert detail["files"]["SKILL.md"] == SKILL_MD


def test_member_management_requires_admin_role(client):
    member = login(client, "tenant-a", "alice")
    admin = login(client, "tenant-a", "admin", role="tenant_admin")

    denied = client.post(
        "/api/admin/members", json={"user_id": "bob", "role": "tenant_admin"}, headers=member
    )
    assert denied.status_code == 403

    created = client.post(
        "/api/admin/members", json={"user_id": "bob", "role": "project_admin"}, headers=admin
    )
    assert created.status_code == 200, created.text
    members = client.get("/api/admin/members", headers=admin).json()
    assert any(m["user_id"] == "bob" and m["role"] == "project_admin" for m in members)

    audit = client.get("/api/admin/audit", headers=admin).json()
    assert any(e["event_type"] == "admin.member.upsert" for e in audit)
