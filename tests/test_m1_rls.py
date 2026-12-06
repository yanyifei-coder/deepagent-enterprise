import asyncio
import os

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./data/test.db")
os.environ.setdefault("SANDBOX_MODE", "mock")

import pytest
from sqlalchemy import select

from agent_harness.app import app  # noqa: F401 - registers routes
from agent_harness.context import Principal
from agent_harness.db import SessionRow, tenant_db

IS_POSTGRES = os.environ.get("DATABASE_URL", "").startswith("postgresql")


def login(client, tenant: str, user: str, role: str = "member") -> dict:
    response = client.post("/api/auth/dev-login", json={
        "tenant_id": tenant, "user_id": user, "role": role,
    })
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


@pytest.mark.skipif(not IS_POSTGRES, reason="RLS is enforced on Postgres only")
def test_rls_hides_rows_of_other_tenants(client):
    admin = login(client, "tenant-a", "admin", role="tenant_admin")
    created = client.post("/api/sessions", json={"title": "rls"}, headers=admin)
    assert created.status_code == 201, created.text
    session_id = created.json()["id"]

    async def cross_tenant_read() -> list[SessionRow]:
        attacker = Principal("tenant-b", "mallory", "tenant_admin")
        async with tenant_db(attacker) as db:
            targeted = await db.execute(
                select(SessionRow).where(SessionRow.id == session_id)
            )
            everything = await db.execute(select(SessionRow))
            return list(targeted.scalars()) + list(everything.scalars())

    rows = asyncio.run(cross_tenant_read())
    assert rows == []
