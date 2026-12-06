import base64
import json
import os
import time
from urllib.parse import parse_qs, unquote, urlparse

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./data/test.db")
os.environ.setdefault("SANDBOX_MODE", "mock")

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_harness import oidc as oidc_helpers
from agent_harness.app import app  # noqa: F401 - registers routes
from agent_harness.config import Settings
from agent_harness.db import MemberRow, SyncSessionFactory

ISSUER = "https://idp.example.com"
CLIENT_ID = "harness-client"
KID = "test-key"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_key_and_jwks():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = key.public_key().public_numbers()
    n = numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")
    jwks = [{"kid": KID, "kty": "RSA", "n": b64url(n), "e": "AQAB"}]
    return key, jwks


def sign_rs256(key, claims) -> str:
    header = {"alg": "RS256", "kid": KID}
    signing = f"{b64url(json.dumps(header).encode())}.{b64url(json.dumps(claims).encode())}"
    signature = key.sign(signing.encode(), asym_padding.PKCS1v15(), hashes.SHA256())
    return f"{signing}.{b64url(signature)}"


def claims_for(nonce: str, user: str = "alice") -> dict:
    return {
        "iss": ISSUER,
        "aud": CLIENT_ID,
        "exp": int(time.time()) + 300,
        "nonce": nonce,
        "preferred_username": user,
        "groups": ["harness-admins"],
    }


@pytest.fixture()
def oidc_env(monkeypatch):
    key, jwks = make_key_and_jwks()
    settings = Settings(
        auth_mode="oidc",
        oidc_issuer=ISSUER,
        oidc_client_id=CLIENT_ID,
        oidc_client_secret="secret",
        oidc_tenant_id="tenant-a",
        oidc_role_mapping=json.dumps({"harness-admins": "tenant_admin"}),
    )
    monkeypatch.setattr("agent_harness.app.get_settings", lambda: settings)
    monkeypatch.setattr("agent_harness.oidc.get_settings", lambda: settings)

    async def fake_discovery(issuer):
        return {
            "authorization_endpoint": f"{ISSUER}/authorize",
            "token_endpoint": f"{ISSUER}/token",
            "jwks_uri": f"{ISSUER}/jwks",
        }

    async def fake_jwks(uri):
        return jwks

    async def fake_exchange(endpoints, code, verifier):
        assert code == "auth-code" and len(verifier) > 40
        return {"id_token": exchange_token_holder["value"]}

    exchange_token_holder = {"value": ""}
    monkeypatch.setattr(oidc_helpers, "discover_endpoints", fake_discovery)
    monkeypatch.setattr(oidc_helpers, "_jwks", fake_jwks)
    monkeypatch.setattr(oidc_helpers, "exchange_code", fake_exchange)
    return {"key": key, "exchange": exchange_token_holder, "settings": settings}


def start_login(client) -> str:
    response = client.get("/api/auth/oidc/login", follow_redirects=False)
    assert response.status_code == 302, response.text
    location = response.headers["location"]
    assert location.startswith(f"{ISSUER}/authorize?")
    query = parse_qs(urlparse(location).query)
    assert query["code_challenge_method"] == ["S256"]
    return query["state"][0]


def finish_login(client, state: str, id_token: str) -> dict:
    response = client.get(
        "/api/auth/oidc/callback", params={"code": "auth-code", "state": state},
        follow_redirects=False,
    )
    assert response.status_code == 302, response.text
    login_code = parse_qs(urlparse(response.headers["location"]).query)["login_code"][0]
    completed = client.post("/api/auth/oidc/complete", json={"login_code": unquote(login_code)})
    assert completed.status_code == 200, completed.text
    return completed.json()


def add_member(user: str, role: str = "member") -> None:
    with SyncSessionFactory() as db:
        db.add(MemberRow(tenant_id="tenant-a", user_id=user, role=role))
        db.commit()


def test_oidc_login_flow_maps_claims_and_provisions(client, oidc_env, monkeypatch):
    add_member("alice")
    state = start_login(client)
    payload = oidc_helpers.read_login_state(state)
    assert payload["nonce"] and payload["verifier"]

    oidc_env["exchange"]["value"] = sign_rs256(oidc_env["key"], claims_for(payload["nonce"]))
    result = finish_login(client, state, oidc_env["exchange"]["value"])

    assert result["principal"]["tenant_id"] == "tenant-a"
    assert result["principal"]["user_id"] == "alice"
    assert result["principal"]["role"] == "tenant_admin"  # via group mapping

    me = client.get("/api/me", headers={"Authorization": f"Bearer {result['token']}"})
    assert me.status_code == 200
    assert me.json()["role"] == "tenant_admin"


def test_oidc_rejects_unprovisioned_user(client, oidc_env):
    state = start_login(client)
    payload = oidc_helpers.read_login_state(state)
    oidc_env["exchange"]["value"] = sign_rs256(
        oidc_env["key"], claims_for(payload["nonce"], user="stranger")
    )
    response = client.get(
        "/api/auth/oidc/callback", params={"code": "auth-code", "state": state},
        follow_redirects=False,
    )
    assert response.status_code == 403


def test_oidc_rejects_tampered_token(client, oidc_env):
    add_member("alice")
    state = start_login(client)
    payload = oidc_helpers.read_login_state(state)
    other_key, _ = make_key_and_jwks()
    oidc_env["exchange"]["value"] = sign_rs256(
        other_key, claims_for(payload["nonce"])
    )
    response = client.get(
        "/api/auth/oidc/callback", params={"code": "auth-code", "state": state},
        follow_redirects=False,
    )
    assert response.status_code == 400


def test_oidc_rejects_expired_token(client, oidc_env):
    add_member("alice")
    state = start_login(client)
    payload = oidc_helpers.read_login_state(state)
    expired = claims_for(payload["nonce"])
    expired["exp"] = int(time.time()) - 10
    oidc_env["exchange"]["value"] = sign_rs256(oidc_env["key"], expired)
    response = client.get(
        "/api/auth/oidc/callback", params={"code": "auth-code", "state": state},
        follow_redirects=False,
    )
    assert response.status_code == 400


def test_dev_login_disabled_in_oidc_mode(client, oidc_env):
    response = client.post("/api/auth/dev-login", json={
        "tenant_id": "tenant-a", "user_id": "alice", "role": "member",
    })
    assert response.status_code == 403


def test_auth_config_reports_mode(client):
    response = client.get("/api/auth/config")
    assert response.status_code == 200
    assert "mode" in response.json() and "sso_enabled" in response.json()
