"""OIDC (authorization code + PKCE) login for private, single-tenant deployments."""

import base64
import hashlib
import json
import secrets
import time
from urllib.parse import urlencode

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from sqlalchemy import select

from .config import get_settings
from .context import Principal
from .db import MemberRow
from .security import decrypt_json, encrypt_json

_jwks_cache: dict[str, tuple[float, dict]] = {}
JWKS_TTL = 3600
ROLE_PRECEDENCE = ["member", "auditor", "project_admin", "tenant_admin"]


def enabled() -> bool:
    return get_settings().auth_mode == "oidc"


def pkce_verifier() -> str:
    return secrets.token_urlsafe(64)[:128]


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


async def discover_endpoints(issuer: str) -> dict:
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.get(
            f"{issuer.rstrip('/')}/.well-known/openid-configuration",
            headers={"Accept": "application/json"},
        )
    response.raise_for_status()
    document = response.json()
    return {
        "authorization_endpoint": document["authorization_endpoint"],
        "token_endpoint": document["token_endpoint"],
        "jwks_uri": document["jwks_uri"],
        "end_session_endpoint": document.get("end_session_endpoint"),
    }


def authorization_url(endpoints: dict, state: str, nonce: str, verifier: str) -> str:
    settings = get_settings()
    params = {
        "response_type": "code",
        "client_id": settings.oidc_client_id,
        "redirect_uri": f"{settings.mcp_oauth_redirect_uri.rsplit('/oauth/', 1)[0]}/oidc/callback",
        "scope": settings.oidc_scopes,
        "state": state,
        "nonce": nonce,
        "code_challenge": pkce_challenge(verifier),
        "code_challenge_method": "S256",
    }
    return f"{endpoints['authorization_endpoint']}?{urlencode(params)}"


def make_login_state(nonce: str, verifier: str, ttl_seconds: int = 600) -> str:
    return encrypt_json({"nonce": nonce, "verifier": verifier}, ttl_seconds=ttl_seconds)


def read_login_state(state: str) -> dict:
    payload = decrypt_json(state)
    if "nonce" not in payload or "verifier" not in payload:
        raise ValueError("invalid login state")
    return payload


def make_login_code(token: str, ttl_seconds: int = 60) -> str:
    return encrypt_json({"token": token}, ttl_seconds=ttl_seconds)


def read_login_code(login_code: str) -> dict:
    payload = decrypt_json(login_code)
    if "token" not in payload:
        raise ValueError("invalid login code")
    return payload


async def exchange_code(endpoints: dict, code: str, verifier: str) -> dict:
    settings = get_settings()
    redirect_uri = f"{settings.mcp_oauth_redirect_uri.rsplit('/oauth/', 1)[0]}/oidc/callback"
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(
            endpoints["token_endpoint"],
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": settings.oidc_client_id,
                "client_secret": settings.oidc_client_secret,
                "code_verifier": verifier,
            },
        )
    response.raise_for_status()
    return response.json()


async def _jwks(jwks_uri: str) -> dict:
    cached = _jwks_cache.get(jwks_uri)
    now = time.time()
    if cached and cached[0] > now:
        return cached[1]
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.get(jwks_uri, headers={"Accept": "application/json"})
    response.raise_for_status()
    _jwks_cache[jwks_uri] = (now + JWKS_TTL, response.json())
    return response.json()


def _verify_rs256(token: str, jwk: dict, signed: bytes, signature: bytes) -> None:
    e = int.from_bytes(base64.urlsafe_b64decode(jwk["e"] + "=" * (-len(jwk["e"]) % 4)), "big")
    n = int.from_bytes(base64.urlsafe_b64decode(jwk["n"] + "=" * (-len(jwk["n"]) % 4)), "big")
    public_key = rsa.RSAPublicNumbers(e, n).public_key()
    try:
        public_key.verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature as exc:
        raise ValueError("signature verification failed") from exc


async def validate_id_token(id_token: str, endpoints: dict, expected_nonce: str) -> dict:
    settings = get_settings()
    try:
        header_b64, payload_b64, signature_b64 = id_token.split(".")
        header = json.loads(base64.urlsafe_b64decode(header_b64 + "=" * (-len(header_b64) % 4)))
        claims = json.loads(base64.urlsafe_b64decode(payload_b64 + "=" * (-len(payload_b64) % 4)))
    except (ValueError, KeyError, json.JSONDecodeError) as exc:
        raise ValueError("malformed id_token") from exc
    if header.get("alg") != "RS256":
        raise ValueError("only RS256 id tokens are accepted")

    jwk = next((k for k in await _jwks(endpoints["jwks_uri"]) if k.get("kid") == header.get("kid")), None)
    if jwk is None:
        raise ValueError("unknown signing key")
    signature = base64.urlsafe_b64decode(signature_b64 + "=" * (-len(signature_b64) % 4))
    _verify_rs256(id_token, jwk, f"{header_b64}.{payload_b64}".encode(), signature)

    if claims.get("iss") != settings.oidc_issuer.rstrip("/"):
        raise ValueError("issuer mismatch")
    if settings.oidc_client_id not in (claims.get("aud") or []):
        raise ValueError("audience mismatch")
    if claims.get("exp", 0) < time.time():
        raise ValueError("id token expired")
    if claims.get("nonce") != expected_nonce:
        raise ValueError("nonce mismatch")
    return claims


def map_principal(claims: dict) -> Principal:
    settings = get_settings()
    user_id = claims.get(settings.oidc_user_claim) or claims.get("sub")
    if not user_id:
        raise ValueError("id token has no user claim")

    mapping = json.loads(settings.oidc_role_mapping or "{}")
    groups = claims.get(settings.oidc_role_claim) or []
    if isinstance(groups, str):
        groups = [groups]
    roles = {mapping.get(group) for group in groups} - {None}
    role = "member"
    for candidate in ROLE_PRECEDENCE:
        if candidate in roles:
            role = candidate

    tenant_id = claims.get("harness_tenant") or settings.oidc_tenant_id
    return Principal(tenant_id, str(user_id), role)


async def require_provisioned(principal: Principal, db) -> None:
    result = await db.execute(
        select(MemberRow).where(
            MemberRow.tenant_id == principal.tenant_id, MemberRow.user_id == principal.user_id
        )
    )
    if result.scalar_one_or_none() is None:
        raise PermissionError("user is not provisioned for this tenant")
