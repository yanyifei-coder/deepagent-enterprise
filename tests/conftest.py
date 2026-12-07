from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

TABLES = [
    "messages",
    "approvals",
    "audit_events",
    "sessions",
    "skill_files",
    "skill_packages",
    "mcp_grants",
    "mcp_connectors",
]


@pytest.fixture()
def client():
    """Shared API test client with per-test table cleanup."""
    from agent_harness.app import app
    from agent_harness.db import SyncSessionFactory

    database_url = __import__("os").environ.get("DATABASE_URL", "")
    if database_url.startswith("sqlite"):
        Path("data").mkdir(exist_ok=True)
        try:
            Path("data/test.db").unlink(missing_ok=True)
        except OSError:
            # sandboxed trash can fail; fall back to clearing rows below
            pass

    with TestClient(app) as test_client:
        with SyncSessionFactory() as db:
            for table in TABLES:
                db.execute(text(f"DELETE FROM {table}"))
            db.commit()
        yield test_client
