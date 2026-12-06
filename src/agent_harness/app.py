import json

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select

from .context import Principal, set_principal
from .db import (
    ApprovalRow,
    SessionFactory,
    SessionRow,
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
