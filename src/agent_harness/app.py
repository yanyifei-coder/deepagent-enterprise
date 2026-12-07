import asyncio
import hashlib
import json
import logging
import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select

from . import mcp as mcp_helpers
from . import oidc as oidc_helpers
from . import skill_spec
from .config import get_settings
from .context import Principal, set_principal
from .db import (
    ApprovalRow,
    McpConnector,
    McpGrant,
    MemberRow,
    ModelConfig,
    SessionFactory,
    SessionRow,
    SkillFile,
    SkillPackage,
    add_audit,
    lifespan,
    list_audit,
    list_messages,
    tenant_db,
)
from .security import issue_token, verify_token
from .service import decide, run


def auth(authorization: str = Header(default="")) -> Principal:
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")
    principal = verify_token(authorization.removeprefix("Bearer ").strip())
    set_principal(principal)
    return principal


def require_role(principal: Principal, *roles: str) -> None:
    if principal.role not in roles:
        raise HTTPException(status_code=403, detail="insufficient role")


class DevLogin(BaseModel):
    tenant_id: str
    user_id: str
    role: str = "member"


class NewSession(BaseModel):
    title: str = "New session"


class RunAttachment(BaseModel):
    id: str
    type: str = "file"
    name: str


class RunRequest(BaseModel):
    prompt: str
    attachments: list[RunAttachment] = []


class DecisionRequest(BaseModel):
    decision: str


class MemberRequest(BaseModel):
    user_id: str
    role: str


class SkillRequest(BaseModel):
    name: str
    description: str = ""
    visibility: str = "shared"
    files: dict[str, str]


class ConnectorRequest(BaseModel):
    name: str
    url: str
    auth_mode: str = "none"  # none | oauth
    scopes: list[str] = []
    tool_allowlist: list[str] = []
    risk_tools: list[str] = []


class ConnectorToggle(BaseModel):
    enabled: bool


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


logger = logging.getLogger(__name__)


app = FastAPI(title="Agent Harness M0", lifespan=lifespan)


@app.get("/api/health")
async def health():
    return {"status": "ok"}


@app.post("/api/auth/dev-login")
async def dev_login(body: DevLogin):
    """Development-only token issuance. Disable via AUTH_MODE=oidc."""
    if get_settings().auth_mode != "dev":
        raise HTTPException(status_code=403, detail="dev login is disabled")
    principal = Principal(body.tenant_id, body.user_id, body.role)
    async with tenant_db(principal) as db:
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            event_type="auth.login", payload={"mode": "dev"},
        )
    return {"token": issue_token(principal), "principal": principal.__dict__}


@app.get("/api/me")
async def me(principal: Principal = Depends(auth)):
    return principal.__dict__


@app.get("/api/auth/config")
async def auth_config():
    settings = get_settings()
    return {"mode": settings.auth_mode, "sso_enabled": oidc_helpers.enabled()}


@app.get("/api/auth/oidc/login")
async def oidc_login():
    if not oidc_helpers.enabled():
        raise HTTPException(status_code=400, detail="oidc login is disabled")
    settings = get_settings()
    endpoints = await oidc_helpers.discover_endpoints(settings.oidc_issuer)
    nonce = secrets.token_urlsafe(16)
    verifier = oidc_helpers.pkce_verifier()
    state = oidc_helpers.make_login_state(nonce, verifier)
    url = oidc_helpers.authorization_url(endpoints, state, nonce, verifier)
    return RedirectResponse(url, status_code=302)


@app.get("/api/auth/oidc/callback")
async def oidc_callback(code: str, state: str):
    try:
        payload = oidc_helpers.read_login_state(state)
        endpoints = await oidc_helpers.discover_endpoints(get_settings().oidc_issuer)
        tokens = await oidc_helpers.exchange_code(endpoints, code, payload["verifier"])
        claims = await oidc_helpers.validate_id_token(
            tokens["id_token"], endpoints, payload["nonce"]
        )
        principal = oidc_helpers.map_principal(claims)
    except ValueError as exc:
        await _audit_login_failure(str(exc))
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    async with tenant_db(principal) as db:
        try:
            await oidc_helpers.require_provisioned(principal, db)
        except PermissionError as exc:
            await add_audit(
                db, tenant_id=principal.tenant_id, user_id=principal.user_id,
                event_type="auth.login.rejected", payload={"reason": str(exc)},
            )
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        login_code = oidc_helpers.make_login_code(issue_token(principal))
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            event_type="auth.login", payload={"mode": "oidc"},
        )
    return RedirectResponse(f"/?{urlencode({'login_code': login_code})}", status_code=302)


async def _audit_login_failure(reason: str) -> None:
    try:
        async with SessionFactory() as db:
            await add_audit(
                db, tenant_id=get_settings().oidc_tenant_id, user_id="unknown",
                event_type="auth.login.failed", payload={"reason": reason},
            )
    except Exception:
        logger.warning("failed to persist oidc login failure audit", exc_info=True)


class LoginCodeRequest(BaseModel):
    login_code: str


@app.post("/api/auth/oidc/complete")
async def oidc_complete(body: LoginCodeRequest):
    try:
        payload = oidc_helpers.read_login_code(body.login_code)
        principal = verify_token(payload["token"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"token": payload["token"], "principal": principal.__dict__}


@app.post("/api/sessions", status_code=201)
async def create_session(body: NewSession, principal: Principal = Depends(auth)):
    session = SessionRow(
        tenant_id=principal.tenant_id, user_id=principal.user_id, title=body.title
    )
    async with tenant_db(principal) as db:
        db.add(session)
        await db.commit()
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            session_id=session.id, event_type="session.created",
            payload={"title": body.title},
        )
    return {"id": session.id, "title": session.title}


@app.get("/api/sessions")
async def list_sessions(principal: Principal = Depends(auth)):
    async with tenant_db(principal) as db:
        result = await db.execute(
            select(SessionRow).where(
                SessionRow.tenant_id == principal.tenant_id,
                SessionRow.user_id == principal.user_id,
            ).order_by(SessionRow.created_at.desc())
        )
        return [
            {"id": s.id, "title": s.title, "created_at": s.created_at.isoformat()}
            for s in result.scalars()
        ]


@app.post("/api/sessions/{session_id}/runs")
async def run_session(session_id: str, body: RunRequest, principal: Principal = Depends(auth)):
    queue: asyncio.Queue[tuple[str, dict] | None] = asyncio.Queue()

    def emit(event: str, data: dict) -> None:
        queue.put_nowait((event, data))

    async def execute() -> None:
        # The agent run happens in a background task so token deltas can be
        # streamed to the client as they arrive instead of after completion.
        async def emit_thinking(piece: str) -> None:
            emit("thinking.delta", {"text": piece})

        try:
            # The generator runs outside the request's context, so rebind the
            # principal for skill backend owner resolution.
            set_principal(principal)
            async with tenant_db(principal) as db:
                result = await db.execute(
                    select(SessionRow).where(
                        SessionRow.id == session_id, SessionRow.tenant_id == principal.tenant_id
                    )
                )
                session = result.scalar_one_or_none()
                if session is None:
                    emit("error", {"detail": "session not found"})
                    return
                emit("run.started", {"session_id": session_id})
                outcome = await run(
                    db, session, body.prompt, principal,
                    on_delta=lambda piece: _emit_delta(emit, piece),
                    on_thinking=emit_thinking,
                    attachments=[
                        {"id": a.id, "type": a.type, "name": a.name}
                        for a in body.attachments
                    ],
                )
                for output in outcome.tool_outputs or []:
                    emit("tool.executed", {
                        "tool_call_id": output["tool_call_id"],
                        "tool_name": output["name"],
                        "args": output["args"],
                        "output": output["output"],
                    })
                if outcome.status == "awaiting_approval":
                    emit("approval.requested", {
                        "approval_id": outcome.approval_id,
                        "command": outcome.command,
                        "kind": "approval",
                        "actions": outcome.actions,
                    })
                else:
                    emit("run.completed", {"text": outcome.text})
        except Exception as exc:
            logger.exception("run failed")
            emit("error", {"detail": str(exc)})
        finally:
            queue.put_nowait(None)

    async def events():
        task = asyncio.create_task(execute())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                event, data = item
                yield _sse(event, data)
        finally:
            task.cancel()

    return StreamingResponse(events(), media_type="text/event-stream")


async def _emit_delta(emit: Callable[[str, dict], None], piece: str) -> None:
    emit("message.delta", {"text": piece})


@app.get("/api/sessions/{session_id}/messages")
async def session_messages(session_id: str, principal: Principal = Depends(auth)):
    async with tenant_db(principal) as db:
        result = await db.execute(
            select(SessionRow).where(
                SessionRow.id == session_id, SessionRow.tenant_id == principal.tenant_id
            )
        )
        if result.scalar_one_or_none() is None:
            raise HTTPException(status_code=404, detail="session not found")
        messages = await list_messages(db, principal.tenant_id, session_id)
        # 审批请求消息附上当前审批状态，回放时前端据此渲染已决收据而非闸门
        approval_ids = {
            m.payload.get("approval_id")
            for m in messages
            if m.payload.get("approval_id")
        }
        approval_status = {}
        if approval_ids:
            rows = await db.execute(
                select(ApprovalRow).where(
                    ApprovalRow.id.in_(approval_ids),
                    ApprovalRow.tenant_id == principal.tenant_id,
                )
            )
            approval_status = {a.id: a.status for a in rows.scalars()}
        enriched = []
        for m in messages:
            payload = dict(m.payload)
            approval_id = payload.get("approval_id")
            if approval_id and approval_id in approval_status:
                payload["approval_status"] = approval_status[approval_id]
            enriched.append({
                "id": m.id, "role": m.role, "content": m.content,
                "payload": payload, "created_at": m.created_at.isoformat(),
            })
        return enriched


@app.get("/api/sessions/{session_id}/audit")
async def session_audit(session_id: str, principal: Principal = Depends(auth)):
    async with tenant_db(principal) as db:
        events = [
            e for e in await list_audit(db, principal.tenant_id, limit=500)
            if e.session_id == session_id
        ]
        return [
            {"event_type": e.event_type, "payload": e.payload, "created_at": e.created_at.isoformat()}
            for e in events
        ]


@app.get("/api/approvals")
async def list_approvals(principal: Principal = Depends(auth)):
    async with tenant_db(principal) as db:
        result = await db.execute(
            select(ApprovalRow).where(
                ApprovalRow.tenant_id == principal.tenant_id,
                ApprovalRow.status == "pending",
            ).order_by(ApprovalRow.created_at.desc())
        )
        return [
            {
                "id": a.id, "session_id": a.session_id, "command": a.command,
                "kind": a.kind, "payload": a.payload,
            }
            for a in result.scalars()
        ]


@app.post("/api/approvals/{approval_id}/decide")
async def decide_approval(
    approval_id: str, body: DecisionRequest, principal: Principal = Depends(auth)
):
    async with tenant_db(principal) as db:
        result = await db.execute(
            select(ApprovalRow).where(
                ApprovalRow.id == approval_id, ApprovalRow.tenant_id == principal.tenant_id
            )
        )
        approval = result.scalar_one_or_none()
        if approval is None:
            raise HTTPException(status_code=404, detail="approval not found")
        try:
            outcome = await decide(db, approval, principal, body.decision)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "status": outcome.status, "text": outcome.text,
            "tool_outputs": outcome.tool_outputs or [],
        }


@app.get("/api/admin/audit")
async def admin_audit(
    principal: Principal = Depends(auth), limit: int = Query(default=100, le=1000)
):
    require_role(principal, "tenant_admin", "platform_admin", "auditor")
    async with tenant_db(principal) as db:
        events = await list_audit(db, principal.tenant_id, limit=limit)
        return [
            {
                "tenant_id": e.tenant_id, "user_id": e.user_id, "session_id": e.session_id,
                "event_type": e.event_type, "payload": e.payload,
                "created_at": e.created_at.isoformat(),
            }
            for e in events
        ]


def _skill_hash(files: dict[str, str]) -> str:
    payload = json.dumps(files, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(payload).hexdigest()


class ModelConfigRequest(BaseModel):
    model: str  # e.g. openai:glm-5.3-flash
    base_url: str | None = None
    api_key: str | None = None  # omitted = keep existing


async def _get_model_config_row(db, tenant_id: str) -> ModelConfig | None:
    result = await db.execute(
        select(ModelConfig).where(ModelConfig.tenant_id == tenant_id)
    )
    return result.scalar_one_or_none()


@app.get("/api/admin/model-config")
async def get_model_config(principal: Principal = Depends(auth)):
    require_role(principal, "tenant_admin", "platform_admin")
    async with tenant_db(principal) as db:
        row = await _get_model_config_row(db, principal.tenant_id)
        if row is None:
            settings = get_settings()
            return {
                "model": settings.model,
                "base_url": settings.openai_base_url or None,
                "api_key_set": bool(settings.openai_api_key),
                "source": "env",
            }
        return {
            "model": row.model,
            "base_url": row.base_url,
            "api_key_set": bool(row.api_key_encrypted),
            "source": "db",
        }


@app.put("/api/admin/model-config")
async def put_model_config(body: ModelConfigRequest, principal: Principal = Depends(auth)):
    require_role(principal, "tenant_admin", "platform_admin")
    if not body.model.startswith("openai:"):
        raise HTTPException(status_code=400, detail="model must use the openai: prefix")
    async with tenant_db(principal) as db:
        row = await _get_model_config_row(db, principal.tenant_id)
        if row is None:
            row = ModelConfig(tenant_id=principal.tenant_id)
            db.add(row)
        row.model = body.model
        row.base_url = body.base_url or None
        if body.api_key:  # empty = keep existing key
            row.api_key_encrypted = mcp_helpers.encrypt_secret(body.api_key)
        row.updated_by = principal.user_id
        row.updated_at = datetime.now(UTC)
        await db.commit()
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            event_type="admin.model_config.updated",
            payload={"model": body.model, "base_url": body.base_url or ""},
        )
        return {"model": row.model, "base_url": row.base_url, "api_key_set": bool(row.api_key_encrypted)}


@app.post("/api/admin/model-config/test")
async def test_model_config(body: ModelConfigRequest, principal: Principal = Depends(auth)):
    """Smoke-test the given model config with a minimal completion."""
    require_role(principal, "tenant_admin", "platform_admin")
    if not body.model.startswith("openai:"):
        raise HTTPException(status_code=400, detail="model must use the openai: prefix")

    from agent_harness.security import decrypt_secret

    async with tenant_db(principal) as db:
        row = await _get_model_config_row(db, principal.tenant_id)
    api_key = body.api_key or (
        decrypt_secret(row.api_key_encrypted)
        if row and row.api_key_encrypted else get_settings().openai_api_key
    )
    base_url = body.base_url or (row.base_url if row else None) or get_settings().openai_base_url

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                f"{(base_url or 'https://api.openai.com/v1').rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
                json={
                    "model": body.model.removeprefix("openai:"),
                    "messages": [{"role": "user", "content": "回复：ok"}],
                },
            )
        if response.status_code == 200:
            return {"ok": True, "status": response.status_code}
        return {"ok": False, "status": response.status_code, "detail": response.text[:200]}
    except httpx.HTTPError as exc:
        return {"ok": False, "status": 0, "detail": str(exc)[:200]}


async def _get_skill(db, tenant_id: str, package_id: str) -> SkillPackage:
    package = await db.execute(
        select(SkillPackage).where(
            SkillPackage.id == package_id, SkillPackage.tenant_id == tenant_id
        )
    )
    result = package.scalar_one_or_none()
    if result is None:
        raise HTTPException(status_code=404, detail="skill package not found")
    return result


@app.get("/api/admin/members")
async def list_members(principal: Principal = Depends(auth)):
    require_role(principal, "tenant_admin", "platform_admin", "auditor")
    async with tenant_db(principal) as db:
        result = await db.execute(
            select(MemberRow).where(MemberRow.tenant_id == principal.tenant_id)
        )
        return [
            {"user_id": m.user_id, "role": m.role, "created_at": m.created_at.isoformat()}
            for m in result.scalars()
        ]


@app.post("/api/admin/members")
async def upsert_member(body: MemberRequest, principal: Principal = Depends(auth)):
    require_role(principal, "tenant_admin", "platform_admin")
    allowed = {"member", "project_admin", "tenant_admin", "auditor"}
    if body.role not in allowed:
        raise HTTPException(status_code=400, detail="unsupported role")
    async with tenant_db(principal) as db:
        result = await db.execute(
            select(MemberRow).where(
                MemberRow.tenant_id == principal.tenant_id, MemberRow.user_id == body.user_id
            )
        )
        member = result.scalar_one_or_none()
        if member is None:
            db.add(MemberRow(
                tenant_id=principal.tenant_id, user_id=body.user_id, role=body.role
            ))
        else:
            member.role = body.role
        await db.commit()
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            event_type="admin.member.upsert",
            payload={"target_user": body.user_id, "role": body.role},
        )
    return {"user_id": body.user_id, "role": body.role}


@app.get("/api/skills")
async def my_skills(principal: Principal = Depends(auth)):
    """Skills visible to the current user: shared layer + their personal layer."""
    async with tenant_db(principal) as db:
        result = await db.execute(
            select(SkillPackage).where(
                SkillPackage.tenant_id == principal.tenant_id,
                SkillPackage.owner_user_id.is_(None) | (SkillPackage.owner_user_id == principal.user_id),
            )
        )
        return [
            {
                "id": p.id, "name": p.name, "description": p.description,
                "visibility": p.visibility, "status": p.status,
                "owner_user_id": p.owner_user_id, "version": p.version,
            }
            for p in result.scalars()
        ]


@app.get("/api/admin/skills")
async def list_skills(principal: Principal = Depends(auth)):
    require_role(principal, "tenant_admin", "platform_admin", "auditor")
    async with tenant_db(principal) as db:
        result = await db.execute(
            select(SkillPackage).where(SkillPackage.tenant_id == principal.tenant_id)
        )
        return [
            {
                "id": p.id, "name": p.name, "description": p.description,
                "visibility": p.visibility, "status": p.status, "version": p.version,
            }
            for p in result.scalars()
        ]


@app.post("/api/admin/skills", status_code=201)
async def create_skill(body: SkillRequest, principal: Principal = Depends(auth)):
    # Personal skills: any member may create their own; shared needs admin.
    if body.visibility == "personal":
        require_role(principal, "member", "project_admin", "tenant_admin", "platform_admin")
    else:
        require_role(principal, "tenant_admin", "platform_admin")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", body.name):
        raise HTTPException(status_code=400, detail="invalid skill name")
    if "SKILL.md" not in body.files:
        raise HTTPException(status_code=400, detail="SKILL.md is required")
    try:
        skill_errors = skill_spec.validate_skill_md(body.name, body.files["SKILL.md"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if skill_errors:
        raise HTTPException(status_code=400, detail="; ".join(skill_errors))
    async with tenant_db(principal) as db:
        owner = principal.user_id if body.visibility == "personal" else None
        exists = await db.execute(
            select(SkillPackage).where(
                SkillPackage.tenant_id == principal.tenant_id,
                SkillPackage.name == body.name,
                SkillPackage.owner_user_id.is_(None) if owner is None
                else SkillPackage.owner_user_id == owner,
            )
        )
        if exists.scalar_one_or_none():
            raise HTTPException(status_code=409, detail="skill name already exists")
        package = SkillPackage(
            tenant_id=principal.tenant_id, name=body.name,
            description=body.description, visibility=body.visibility,
            owner_user_id=owner,
            status="draft", content_hash=_skill_hash(body.files),
        )
        db.add(package)
        await db.flush()
        for path, content in body.files.items():
            db.add(SkillFile(package_id=package.id, path=path, content=content))
        await db.commit()
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            event_type="admin.skill.created",
            payload={"package_id": package.id, "name": body.name},
        )
    return {"id": package.id, "name": package.name, "status": package.status}


@app.get("/api/admin/skills/{package_id}")
async def get_skill(package_id: str, principal: Principal = Depends(auth)):
    require_role(principal, "tenant_admin", "platform_admin", "auditor")
    async with tenant_db(principal) as db:
        package = await _get_skill(db, principal.tenant_id, package_id)
        files = await db.execute(
            select(SkillFile).where(SkillFile.package_id == package.id)
        )
        return {
            "id": package.id, "name": package.name, "description": package.description,
            "visibility": package.visibility, "status": package.status,
            "version": package.version, "content_hash": package.content_hash,
            "files": {f.path: f.content for f in files.scalars()},
        }


async def _set_skill_status(
    package_id: str, status: str, principal: Principal
) -> dict:
    async with tenant_db(principal) as db:
        package = await _get_skill(db, principal.tenant_id, package_id)
        if status == "published":
            files = await db.execute(
                select(SkillFile).where(SkillFile.package_id == package.id)
            )
            contents = {f.path: f.content for f in files.scalars()}
            if "SKILL.md" not in contents:
                raise HTTPException(status_code=400, detail="SKILL.md is required")
            try:
                publish_errors = skill_spec.validate_skill_md(
                    package.name, contents["SKILL.md"]
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if publish_errors:
                raise HTTPException(
                    status_code=400, detail="; ".join(publish_errors)
                )
            package.content_hash = _skill_hash(contents)
            if package.status == "published":
                package.version += 1
        package.status = status
        package.updated_at = datetime.now(UTC)
        await db.commit()
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            event_type="admin.skill.status",
            payload={"package_id": package.id, "status": status, "version": package.version},
        )
        return {"id": package.id, "status": package.status, "version": package.version}


@app.post("/api/admin/skills/{package_id}/publish")
async def publish_skill(package_id: str, principal: Principal = Depends(auth)):
    async with tenant_db(principal) as db:
        package = await _get_skill(db, principal.tenant_id, package_id)
        owns = (
            package.visibility == "personal"
            and package.owner_user_id == principal.user_id
        )
    require_role(principal, *(["member", "project_admin", "tenant_admin", "platform_admin"]
                             if owns else ["tenant_admin", "platform_admin"]))
    return await _set_skill_status(package_id, "published", principal)


@app.post("/api/admin/skills/{package_id}/unpublish")
async def unpublish_skill(package_id: str, principal: Principal = Depends(auth)):
    async with tenant_db(principal) as db:
        package = await _get_skill(db, principal.tenant_id, package_id)
        owns = (
            package.visibility == "personal"
            and package.owner_user_id == principal.user_id
        )
    require_role(principal, *(["member", "project_admin", "tenant_admin", "platform_admin"]
                             if owns else ["tenant_admin", "platform_admin"]))
    return await _set_skill_status(package_id, "draft", principal)


@app.get("/api/admin/mcp/connectors")
async def list_connectors(principal: Principal = Depends(auth)):
    require_role(principal, "tenant_admin", "platform_admin", "auditor")
    async with tenant_db(principal) as db:
        result = await db.execute(
            select(McpConnector).where(McpConnector.tenant_id == principal.tenant_id)
        )
        return [
            {
                "id": c.id, "name": c.name, "url": c.url, "auth_mode": c.auth_mode,
                "scopes": c.scopes, "tool_allowlist": c.tool_allowlist,
                "risk_tools": c.risk_tools, "enabled": c.enabled,
            }
            for c in result.scalars()
        ]


@app.post("/api/admin/mcp/connectors", status_code=201)
async def create_connector(body: ConnectorRequest, principal: Principal = Depends(auth)):
    require_role(principal, "tenant_admin", "platform_admin")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", body.name):
        raise HTTPException(status_code=400, detail="invalid connector name")
    if body.auth_mode not in {"none", "oauth"}:
        raise HTTPException(status_code=400, detail="unsupported auth_mode")
    try:
        url = mcp_helpers.validate_connector_url(body.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    async with tenant_db(principal) as db:
        exists = await db.execute(
            select(McpConnector).where(
                McpConnector.tenant_id == principal.tenant_id, McpConnector.name == body.name
            )
        )
        if exists.scalar_one_or_none():
            raise HTTPException(status_code=409, detail="connector name already exists")
        connector = McpConnector(
            tenant_id=principal.tenant_id, name=body.name, url=url,
            auth_mode=body.auth_mode, scopes=body.scopes,
            tool_allowlist=body.tool_allowlist, risk_tools=body.risk_tools,
            enabled=True,
        )
        db.add(connector)
        await db.commit()
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            event_type="admin.mcp_connector.created",
            payload={"connector_id": connector.id, "name": body.name, "url": url},
        )
    return {"id": connector.id, "name": connector.name, "enabled": True}


@app.patch("/api/admin/mcp/connectors/{connector_id}")
async def toggle_connector(
    connector_id: str, body: ConnectorToggle, principal: Principal = Depends(auth)
):
    require_role(principal, "tenant_admin", "platform_admin")
    async with tenant_db(principal) as db:
        result = await db.execute(
            select(McpConnector).where(
                McpConnector.id == connector_id, McpConnector.tenant_id == principal.tenant_id
            )
        )
        connector = result.scalar_one_or_none()
        if connector is None:
            raise HTTPException(status_code=404, detail="connector not found")
        connector.enabled = body.enabled
        await db.commit()
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            event_type="admin.mcp_connector.toggled",
            payload={"connector_id": connector.id, "enabled": body.enabled},
        )
    return {"id": connector_id, "enabled": body.enabled}


@app.get("/api/mcp/connectors")
async def my_connectors(principal: Principal = Depends(auth)):
    async with tenant_db(principal) as db:
        result = await db.execute(
            select(McpConnector).where(
                McpConnector.tenant_id == principal.tenant_id, McpConnector.enabled.is_(True)
            )
        )
        grants = await db.execute(
            select(McpGrant).where(
                McpGrant.tenant_id == principal.tenant_id, McpGrant.user_id == principal.user_id
            )
        )
        connected = {g.connector_id for g in grants.scalars()}
        return [
            {
                "id": c.id, "name": c.name, "auth_mode": c.auth_mode,
                "connected": c.id in connected or c.auth_mode == "none",
            }
            for c in result.scalars()
        ]


@app.post("/api/mcp/connectors/{connector_id}/authorize")
async def authorize_connector(connector_id: str, principal: Principal = Depends(auth)):
    async with tenant_db(principal) as db:
        result = await db.execute(
            select(McpConnector).where(
                McpConnector.id == connector_id, McpConnector.tenant_id == principal.tenant_id,
                McpConnector.enabled.is_(True),
            )
        )
        connector = result.scalar_one_or_none()
        if connector is None:
            raise HTTPException(status_code=404, detail="connector not found")
        if connector.auth_mode != "oauth":
            raise HTTPException(status_code=400, detail="connector does not use oauth")
        verifier = secrets.token_urlsafe(64)[:128]
        state = mcp_helpers.make_state(principal, connector.id, verifier)
        endpoints = await mcp_helpers.discover_auth_endpoints(connector.url)
        if endpoints.get("registration_endpoint") and not connector.client_id_registered:
            connector.client_id_registered = await mcp_helpers.register_client(
                connector, endpoints
            )
            await db.commit()
        url = mcp_helpers.authorization_url(
            connector, endpoints, state, mcp_helpers.pkce_challenge(verifier)
        )
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            event_type="mcp.oauth.started", payload={"connector_id": connector.id},
        )
    return {"authorize_url": url}


@app.get("/api/mcp/oauth/callback")
async def oauth_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
):
    if error:
        raise HTTPException(
            status_code=400,
            detail=f"MCP server returned authorization error: {error} - {error_description or ''}",
        )
    if not code or not state:
        raise HTTPException(status_code=422, detail="callback requires code and state")
    try:
        payload = mcp_helpers.read_state(state)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    tenant_id = payload["tenant_id"]
    user_id = payload["user_id"]
    principal = Principal(tenant_id, user_id, "member")
    async with tenant_db(principal) as db:
        result = await db.execute(
            select(McpConnector).where(
                McpConnector.id == payload["connector_id"],
                McpConnector.tenant_id == tenant_id,
            )
        )
        connector = result.scalar_one_or_none()
        if connector is None:
            raise HTTPException(status_code=404, detail="connector not found")
        token = await mcp_helpers.exchange_code(connector, code, payload["verifier"])
        grant_result = await db.execute(
            select(McpGrant).where(
                McpGrant.tenant_id == tenant_id, McpGrant.user_id == user_id,
                McpGrant.connector_id == connector.id,
            )
        )
        grant = grant_result.scalar_one_or_none()
        if grant is None:
            grant = McpGrant(
                tenant_id=tenant_id, user_id=user_id, connector_id=connector.id
            )
            db.add(grant)
        grant.access_token = mcp_helpers.encrypt_token(token["access_token"])
        grant.refresh_token = (
            mcp_helpers.encrypt_token(token["refresh_token"])
            if token.get("refresh_token") else None
        )
        grant.scope = token.get("scope", "")
        expires_in = token.get("expires_in")
        grant.expires_at = (
            datetime.now(UTC) + timedelta(seconds=int(expires_in)) if expires_in else None
        )
        await db.commit()
        await add_audit(
            db, tenant_id=tenant_id, user_id=user_id,
            event_type="mcp.oauth.connected", payload={"connector_id": connector.id},
        )
        status = "connected"
    # 授权完成落地页：把用户带回前端并携带结果，而不是裸 JSON
    from .config import get_settings

    target = f"{get_settings().web_origin}/?mcp_oauth={status}&connector={connector.id}"
    return RedirectResponse(target, status_code=302)


@app.post("/api/mcp/connectors/{connector_id}/disconnect")
async def disconnect_connector(connector_id: str, principal: Principal = Depends(auth)):
    async with tenant_db(principal) as db:
        result = await db.execute(
            select(McpGrant).where(
                McpGrant.connector_id == connector_id,
                McpGrant.tenant_id == principal.tenant_id,
                McpGrant.user_id == principal.user_id,
            )
        )
        grant = result.scalar_one_or_none()
        if grant is None:
            raise HTTPException(status_code=404, detail="grant not found")
        await db.delete(grant)
        await db.commit()
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            event_type="mcp.oauth.disconnected", payload={"connector_id": connector_id},
        )
    return {"status": "disconnected"}
