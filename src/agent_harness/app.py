import hashlib
import json
import re
from datetime import UTC, datetime

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select

from .context import Principal, set_principal
from .db import (
    ApprovalRow,
    MemberRow,
    SessionFactory,
    SessionRow,
    SkillFile,
    SkillPackage,
    add_audit,
    lifespan,
    list_audit,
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


class RunRequest(BaseModel):
    prompt: str


class DecisionRequest(BaseModel):
    decision: str


class MemberRequest(BaseModel):
    user_id: str
    role: str


class SkillRequest(BaseModel):
    name: str
    description: str = ""
    visibility: str = "tenant"
    files: dict[str, str]


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


app = FastAPI(title="Agent Harness M0", lifespan=lifespan)


@app.get("/api/health")
async def health():
    return {"status": "ok"}


@app.post("/api/auth/dev-login")
async def dev_login(body: DevLogin):
    """Development-only token issuance. M1 replaces this with OIDC/SAML."""
    principal = Principal(body.tenant_id, body.user_id, body.role)
    async with SessionFactory() as db:
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            event_type="auth.login", payload={"mode": "dev"},
        )
    return {"token": issue_token(principal), "principal": principal.__dict__}


@app.get("/api/me")
async def me(principal: Principal = Depends(auth)):
    return principal.__dict__


@app.post("/api/sessions", status_code=201)
async def create_session(body: NewSession, principal: Principal = Depends(auth)):
    session = SessionRow(
        tenant_id=principal.tenant_id, user_id=principal.user_id, title=body.title
    )
    async with SessionFactory() as db:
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
    async with SessionFactory() as db:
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
    async def events():
        async with SessionFactory() as db:
            result = await db.execute(
                select(SessionRow).where(
                    SessionRow.id == session_id, SessionRow.tenant_id == principal.tenant_id
                )
            )
            session = result.scalar_one_or_none()
            if session is None:
                yield _sse("error", {"detail": "session not found"})
                return
            yield _sse("run.started", {"session_id": session_id})
            outcome = await run(db, session, body.prompt, principal)
            for output in outcome.tool_outputs or []:
                yield _sse("tool.executed", {"output": output})
            if outcome.status == "awaiting_approval":
                yield _sse("approval.requested", {
                    "approval_id": outcome.approval_id, "command": outcome.command,
                })
            else:
                yield _sse("run.completed", {"text": outcome.text})

    return StreamingResponse(events(), media_type="text/event-stream")


@app.get("/api/sessions/{session_id}/audit")
async def session_audit(session_id: str, principal: Principal = Depends(auth)):
    async with SessionFactory() as db:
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
    async with SessionFactory() as db:
        result = await db.execute(
            select(ApprovalRow).where(
                ApprovalRow.tenant_id == principal.tenant_id,
                ApprovalRow.status == "pending",
            ).order_by(ApprovalRow.created_at.desc())
        )
        return [
            {"id": a.id, "session_id": a.session_id, "command": a.command}
            for a in result.scalars()
        ]


@app.post("/api/approvals/{approval_id}/decide")
async def decide_approval(
    approval_id: str, body: DecisionRequest, principal: Principal = Depends(auth)
):
    async with SessionFactory() as db:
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
    async with SessionFactory() as db:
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
    async with SessionFactory() as db:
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
    async with SessionFactory() as db:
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


@app.get("/api/admin/skills")
async def list_skills(principal: Principal = Depends(auth)):
    require_role(principal, "tenant_admin", "platform_admin", "auditor")
    async with SessionFactory() as db:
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
    require_role(principal, "tenant_admin", "platform_admin")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", body.name):
        raise HTTPException(status_code=400, detail="invalid skill name")
    if "SKILL.md" not in body.files:
        raise HTTPException(status_code=400, detail="SKILL.md is required")
    async with SessionFactory() as db:
        exists = await db.execute(
            select(SkillPackage).where(
                SkillPackage.tenant_id == principal.tenant_id, SkillPackage.name == body.name
            )
        )
        if exists.scalar_one_or_none():
            raise HTTPException(status_code=409, detail="skill name already exists")
        package = SkillPackage(
            tenant_id=principal.tenant_id, name=body.name,
            description=body.description, visibility=body.visibility,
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
    async with SessionFactory() as db:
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
    async with SessionFactory() as db:
        package = await _get_skill(db, principal.tenant_id, package_id)
        if status == "published":
            files = await db.execute(
                select(SkillFile).where(SkillFile.package_id == package.id)
            )
            contents = {f.path: f.content for f in files.scalars()}
            if "SKILL.md" not in contents:
                raise HTTPException(status_code=400, detail="SKILL.md is required")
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
    require_role(principal, "tenant_admin", "platform_admin")
    return await _set_skill_status(package_id, "published", principal)


@app.post("/api/admin/skills/{package_id}/unpublish")
async def unpublish_skill(package_id: str, principal: Principal = Depends(auth)):
    require_role(principal, "tenant_admin", "platform_admin")
    return await _set_skill_status(package_id, "draft", principal)
