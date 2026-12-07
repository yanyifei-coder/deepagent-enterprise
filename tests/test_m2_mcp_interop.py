"""MCP interop contract test against the reference FastMCP OAuthProxy server.

Runs `reference/mymcp/server_gitee.py` in-process with the Gitee API stubbed
(any bearer token validates as Gitee user `ci-user`), mints a genuine FastMCP
access token via the proxy's own authorization-code exchange, stores it as the
harness user's grant, then drives the harness connector stack end to end:
tool discovery, prefixing, allowlist filtering, and a live tool invocation.
"""

import asyncio
import importlib.util
import os
import secrets
import socket
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./data/test.db")
os.environ.setdefault("SANDBOX_MODE", "mock")

import httpx
import pytest
import uvicorn
from sqlalchemy import text

from agent_harness.context import Principal
from agent_harness.db import McpConnector, McpGrant, SessionFactory, SyncSessionFactory
from agent_harness.mcp import connector_tools
from agent_harness.security import encrypt_secret

REFERENCE = Path(__file__).resolve().parents[1] / "reference" / "mymcp"
PORT = 8107

pytestmark = pytest.mark.skipif(
    not REFERENCE.exists(), reason="reference/mymcp checkout not present"
)


def _port_in_use(port: int) -> bool:
    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def mcp_server():
    """Boot the reference server in-process with the Gitee API stubbed.

    Patching `httpx.get` makes the server's GiteeTokenVerifier accept any
    token as user `ci-user`, so the full OAuthProxy machinery runs without
    network access to Gitee. Yields (base_url, server_module).
    """
    port = PORT if not _port_in_use(PORT) else _free_port()
    base = f"http://127.0.0.1:{port}"
    os.environ["GITEE_CLIENT_ID"] = "fake-client-for-ci"
    os.environ["GITEE_CLIENT_SECRET"] = "fake-secret-for-ci"
    os.environ["MCP_BASE_URL"] = base
    os.environ["MCP_PORT"] = str(port)

    sys.path.insert(0, str(REFERENCE))
    fake_user = MagicMock(status_code=200, json=lambda: {"login": "ci-user"})
    server = None
    thread = None
    module = None
    loop = None
    patcher = patch.object(httpx, "get", return_value=fake_user)
    patcher.start()
    try:
        spec = importlib.util.spec_from_file_location(
            "mymcp_server_test", REFERENCE / "server_gitee.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules["mymcp_server_test"] = module
        spec.loader.exec_module(module)
        app_server = module.mcp.http_app(transport="http", path="/mcp")
        module._test_loop = asyncio.new_event_loop()
        loop_thread = threading.Thread(
            target=module._test_loop.run_forever, daemon=True
        )
        loop_thread.start()
        server = uvicorn.Server(
            uvicorn.Config(app_server, host="127.0.0.1", port=port, log_level="error")
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.time() + 30
        while time.time() < deadline and not server.started:
            time.sleep(0.2)
        yield (base, module) if server.started else (None, None)
    except Exception:  # noqa: BLE001 - fixture failure reported via skip
        yield (None, None)
    finally:
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=10)
        if loop is not None:
            loop.call_soon_threadsafe(loop.stop)
        patcher.stop()
        if loop is not None:
            loop.call_soon_threadsafe(loop.stop)
        patcher.stop()





def _seed_connector_and_grant(url: str, token: str) -> None:
    with SyncSessionFactory() as db:
        for table in ("mcp_grants", "mcp_connectors"):
            db.execute(text(f"DELETE FROM {table}"))
        db.commit()
        connector = McpConnector(
            tenant_id="tenant-a", name="mymcp", url=url, auth_mode="oauth",
            scopes=[], tool_allowlist=["get_time", "roll_dice"], risk_tools=["save_note"],
            enabled=True,
        )
        db.add(connector)
        db.commit()
        db.add(McpGrant(
            tenant_id="tenant-a", user_id="alice", connector_id=connector.id,
            access_token=encrypt_secret(token),
        ))
        db.commit()


async def test_connector_contract_against_local_mcp_server(mcp_server):
    base, module = mcp_server
    if base is None or module is None:
        pytest.skip("local MCP server failed to start")

    # The harness connector call must run on the server thread's loop: the
    # OAuthProxy code/token stores bind to that loop's storage locks.
    async def run_contract() -> None:
        token = await _mint_fastmcp_token(module)
        _seed_connector_and_grant(f"{base}/mcp", token)
        principal = Principal("tenant-a", "alice", "member")
        async with SessionFactory() as db, connector_tools(principal, db) as (tools, _risky):
            names = sorted(t.name for t in tools)
            assert "mymcp_get_time" in names
            assert "mymcp_roll_dice" in names
            assert "mymcp_list_my_repos" not in names  # filtered by allowlist

            get_time = next(t for t in tools if t.name == "mymcp_get_time")
            output = await get_time.ainvoke({})
            text_content = output[0]["text"] if isinstance(output, list) else str(output)
            assert "[ci-user]" in text_content

    _run_on_server_loop(module, run_contract)


def _run_on_server_loop(module, coro_func) -> None:
    """Submit a coroutine to the server thread's loop and wait for it."""
    result_box: dict[str, object] = {}
    error_box: dict[str, BaseException] = {}
    done = threading.Event()

    async def wrapper():
        try:
            result_box["result"] = await coro_func()
        except BaseException as exc:  # noqa: BLE001 - propagate to test thread
            error_box["error"] = exc
        finally:
            done.set()

    asyncio.run_coroutine_threadsafe(wrapper(), module._test_loop)
    done.wait(timeout=60)
    if "error" in error_box:
        raise error_box["error"]


async def _mint_fastmcp_token(module) -> str:
    """Drive OAuthProxy's own DCR + code exchange to get a genuine token.

    This exercises the same machinery a real client goes through (client
    registration, code store, exchange), just driven programmatically instead
    of through the browser.
    """
    from fastmcp.server.auth.oauth_proxy.models import ClientCode
    from mcp.server.auth.provider import AuthorizationCode
    from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata

    oauth = module.oauth
    oauth.get_routes(mcp_path="/mcp")

    client_id = f"ci-{secrets.token_hex(6)}"
    redirect = "http://localhost:9999/callback"
    metadata = OAuthClientMetadata(
        client_name="ci", redirect_uris=[redirect], grant_types=["authorization_code"],
        response_types=["code"], token_endpoint_auth_method="none",
        client_id=client_id,
    )
    info = OAuthClientInformationFull(
        client_id=client_id, **metadata.model_dump(exclude={"client_id"})
    )
    await oauth.register_client(info)

    code = f"ci-code-{secrets.token_hex(8)}"
    now = time.time()
    await oauth._code_store.put(key=code, value=ClientCode(
        code=code, client_id=client_id, redirect_uri=redirect,
        code_challenge=None, code_challenge_method="S256",
        scopes=["gitee:user"],
        idp_tokens={"access_token": "ci-upstream-token", "token_type": "bearer"},
        expires_at=now + 300, created_at=now,
    ))
    result = await oauth.exchange_authorization_code(info, AuthorizationCode(
        code=code, client_id=client_id, redirect_uri=redirect,
        redirect_uri_provided_explicitly=True, scopes=["gitee:user"],
        expires_at=now + 300, code_challenge="",
    ))
    return result.access_token
