import base64
import hashlib
import hmac
import json
import time

from fastapi import Header, HTTPException

from .config import get_settings
from .context import Principal


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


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
