import base64
import binascii
import hashlib
import hmac
import json
import secrets
import time

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Header, HTTPException

from .config import get_settings
from .context import Principal


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _secret_box() -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(get_settings().auth_secret.encode()).digest())
    return Fernet(key)


def encrypt_secret(secret: str) -> str:
    return _secret_box().encrypt(secret.encode()).decode()


def decrypt_secret(secret: str) -> str:
    return _secret_box().decrypt(secret.encode()).decode()


def encrypt_json(payload: dict, ttl_seconds: int = 600) -> str:
    payload = {**payload, "exp": int(time.time()) + ttl_seconds, "nonce": secrets.token_hex(16)}
    return _secret_box().encrypt(json.dumps(payload).encode()).decode()


def decrypt_json(token: str) -> dict:
    try:
        payload = json.loads(_secret_box().decrypt(token.encode()).decode())
    except (InvalidToken, ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise ValueError("invalid signed payload") from exc
    if payload.get("exp", 0) < time.time():
        raise ValueError("signed payload expired")
    return payload


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def issue_token(principal: Principal, ttl_seconds: int = 3600) -> str:
    payload = {
        "tenant_id": principal.tenant_id,
        "user_id": principal.user_id,
        "role": principal.role,
        "exp": int(time.time()) + ttl_seconds,
    }
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    signature = _b64(
        hmac.new(get_settings().auth_secret.encode(), body.encode(), hashlib.sha256).digest()
    )
    return f"{body}.{signature}"


def verify_token(token: str) -> Principal:
    try:
        body, signature = token.split(".", 1)
        expected = _b64(
            hmac.new(get_settings().auth_secret.encode(), body.encode(), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(signature, expected):
            raise ValueError("bad signature")
        payload = json.loads(_unb64(body))
        if payload["exp"] < time.time():
            raise ValueError("expired")
        return Principal(
            tenant_id=payload["tenant_id"],
            user_id=payload["user_id"],
            role=payload["role"],
        )
    except Exception as exc:
        raise HTTPException(status_code=401, detail="invalid token") from exc


def principal_from_header(authorization: str = Header(default="")) -> Principal:
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")
    return verify_token(authorization.removeprefix("Bearer ").strip())
