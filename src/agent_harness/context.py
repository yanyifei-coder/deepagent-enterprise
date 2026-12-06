from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    user_id: str
    role: str


_principal: ContextVar[Principal | None] = ContextVar("principal", default=None)


def set_principal(principal: Principal):
    return _principal.set(principal)


def reset_principal(token):
    _principal.reset(token)


def current_principal() -> Principal | None:
    return _principal.get()
