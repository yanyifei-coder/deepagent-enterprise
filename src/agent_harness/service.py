import json
from dataclasses import dataclass

from langchain_core.messages import ToolMessage
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .context import Principal
from .db import ApprovalRow, SessionRow, add_audit
from .harness import build_agent
from .middleware import tool_log


@dataclass
class RunResult:
    status: str
    text: str = ""
    approval_id: str | None = None
    command: str | None = None
    tool_outputs: list[str] | None = None


def _interrupt_command(result: dict) -> str | None:
    interrupts = result.get("__interrupt__") or []
    if not interrupts:
        return None
    value = interrupts[0].value
    return value.get("command") if isinstance(value, dict) else None


def _final_text(result: dict) -> str:
    messages = result.get("messages", [])
    if messages and hasattr(messages[-1], "content"):
        content = messages[-1].content
        return content if isinstance(content, str) else json.dumps(content)
    return ""


def _tool_outputs(result: dict, known_ids: set[str]) -> list[str]:
    return [
        message.content if isinstance(message.content, str) else json.dumps(message.content)
        for message in result.get("messages", [])
        if isinstance(message, ToolMessage) and message.id not in known_ids
    ]


def _existing_tool_ids(agent, config: dict) -> set[str]:
    try:
        state = agent.get_state(config)
        messages = (state.values or {}).get("messages", [])
    except Exception:  # noqa: BLE001 - a missing thread has no prior tool messages
        return set()
    return {m.id for m in messages if isinstance(m, ToolMessage)}


async def _audit_tool_calls(db: AsyncSession, session: SessionRow, principal: Principal, calls: list[dict]):
    for call in calls:
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            session_id=session.id, event_type="tool.call", payload=call,
        )


async def run(db: AsyncSession, session: SessionRow, prompt: str, principal: Principal) -> RunResult:
    token = tool_log.set([])
    try:
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            session_id=session.id, event_type="run.started", payload={"prompt": prompt},
        )
        agent = build_agent(principal)
        config = {"configurable": {"thread_id": session.id}}
        known_ids = _existing_tool_ids(agent, config)
        result = await agent.ainvoke(
            {"messages": [{"role": "user", "content": prompt}]},
            config=config,
        )
        tool_outputs = _tool_outputs(result, known_ids)
        calls = tool_log.get() or []
        await _audit_tool_calls(db, session, principal, calls)

        command = _interrupt_command(result)
        if command:
            approval = ApprovalRow(
                tenant_id=principal.tenant_id, user_id=principal.user_id,
                session_id=session.id, command=command,
            )
            db.add(approval)
            await db.commit()
            await add_audit(
                db, tenant_id=principal.tenant_id, user_id=principal.user_id,
                session_id=session.id, event_type="approval.requested",
                payload={"approval_id": approval.id, "command": command},
            )
            return RunResult(
                status="awaiting_approval", approval_id=approval.id, command=command,
                tool_outputs=tool_outputs,
            )

        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            session_id=session.id, event_type="run.completed",
            payload={"text": _final_text(result)},
        )
        return RunResult(
            status="completed", text=_final_text(result), tool_outputs=tool_outputs
        )
    finally:
        tool_log.reset(token)


async def decide(
    db: AsyncSession, approval: ApprovalRow, principal: Principal, decision: str
) -> RunResult:
    if approval.tenant_id != principal.tenant_id:
        raise PermissionError("cross-tenant approval access denied")
    if decision not in {"approve", "reject"}:
        raise ValueError("decision must be approve or reject")
    if approval.status != "pending":
        raise ValueError("approval already decided")

    approval.status = decision
    await db.commit()
    await add_audit(
        db, tenant_id=principal.tenant_id, user_id=principal.user_id,
        session_id=approval.session_id, event_type="approval.decided",
        payload={"approval_id": approval.id, "decision": decision},
    )

    result = await db.execute(
        select(SessionRow).where(
            SessionRow.id == approval.session_id, SessionRow.tenant_id == principal.tenant_id
        )
    )
    session = result.scalar_one()
    token = tool_log.set([])
    try:
        agent = build_agent(principal)
        config = {"configurable": {"thread_id": session.id}}
        known_ids = _existing_tool_ids(agent, config)
        resumed = await agent.ainvoke(
            Command(resume=decision),
            config=config,
        )
        await _audit_tool_calls(db, session, principal, tool_log.get() or [])
        text = _final_text(resumed)
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            session_id=session.id, event_type="run.completed",
            payload={"text": text, "after_approval": approval.id},
        )
        return RunResult(
            status="completed", text=text,
            tool_outputs=_tool_outputs(resumed, known_ids),
        )
    finally:
        tool_log.reset(token)
