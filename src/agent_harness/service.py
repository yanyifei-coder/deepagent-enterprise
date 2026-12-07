import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from langchain_core.messages import AIMessageChunk, ToolMessage
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .context import Principal
from .db import ApprovalRow, SessionRow, add_audit, add_message
from .harness import build_agent
from .mcp import connector_tools
from .middleware import tool_log


@dataclass
class RunResult:
    status: str
    text: str = ""
    approval_id: str | None = None
    command: str | None = None
    tool_outputs: list[dict] | None = None
    deltas: list[str] = field(default_factory=list)  # streamed token pieces
    actions: list[dict] = field(default_factory=list)  # pending approval actions


DeltaCallback = Callable[[str], Awaitable[None]]
ThinkingCallback = Callable[[str], Awaitable[None]]


def _interrupt_info(result: dict) -> dict | None:
    """Normalize command approvals and standard HITL tool approvals."""
    interrupts = result.get("__interrupt__") or []
    if not interrupts:
        return None
    value = interrupts[0].value
    if not isinstance(value, dict):
        return None
    if value.get("command"):
        command = value["command"]
        return {
            "kind": "command",
            "command": command,
            "actions": [{"name": "execute", "args": {"command": command}}],
        }
    actions = value.get("action_requests") or []
    if actions:
        normalized = [
            {
                "name": action.get("name"),
                "args": action.get("args", action.get("arguments", {})),
            }
            for action in actions
        ]
        return {"kind": "tool", "command": "", "actions": normalized}
    return None


def _final_text(result: dict) -> str:
    messages = result.get("messages", [])
    if messages and hasattr(messages[-1], "content"):
        content = messages[-1].content
        return content if isinstance(content, str) else json.dumps(content)
    return ""


def _tool_outputs(result: dict, known_ids: set[str]) -> list[dict]:
    """Structured tool executions for the UI: name, args, output, call id."""
    outputs = [
        {
            "tool_call_id": message.tool_call_id,
            "output": message.content if isinstance(message.content, str) else json.dumps(message.content),
        }
        for message in result.get("messages", [])
        if isinstance(message, ToolMessage) and message.id not in known_ids
    ]
    calls = {
        call.get("tool_call_id"): call
        for call in reversed(tool_log.get() or [])
        if call.get("tool_call_id")
    }
    for output in outputs:
        call = calls.get(output["tool_call_id"])
        output["name"] = call["tool"] if call else "tool"
        output["args"] = call.get("args") if call else {}
    return outputs


async def _existing_tool_ids(agent, config: dict) -> set[str]:
    try:
        state = await agent.aget_state(config)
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


async def run(
    db: AsyncSession,
    session: SessionRow,
    prompt: str,
    principal: Principal,
    on_delta: DeltaCallback | None = None,
    attachments: list[dict] | None = None,
    on_thinking: ThinkingCallback | None = None,
) -> RunResult:
    token = tool_log.set([])
    try:
        await add_audit(
            db, tenant_id=principal.tenant_id, user_id=principal.user_id,
            session_id=session.id, event_type="run.started",
            payload={"prompt": prompt},
        )
        await add_message(
            db, tenant_id=principal.tenant_id, session_id=session.id,
            role="user", content=prompt,
            payload={"attachments": attachments} if attachments else None,
        )
        async with connector_tools(principal, db) as (tools, risky):
            interrupt_on = {
                name: {"allowed_decisions": ["approve", "reject"]} for name in risky
            }
            agent = build_agent(principal, tools=tools, interrupt_on=interrupt_on)
            config = {"configurable": {"thread_id": session.id}}
            known_ids = await _existing_tool_ids(agent, config)
            deltas: list[str] = []
            reasoning: list[str] = []
            result = None
            async for mode, chunk in agent.astream(
                {"messages": [{"role": "user", "content": prompt}]},
                config=config,
                stream_mode=["messages", "values"],
            ):
                if mode == "messages":
                    message_chunk = chunk[0]
                    # 模型的思考内容（GLM 等模型的 reasoning_content 字段）
                    thinking = getattr(message_chunk, "additional_kwargs", {}).get(
                        "reasoning_content"
                    ) or getattr(message_chunk, "reasoning_content", None)
                    if isinstance(message_chunk, AIMessageChunk) and thinking:
                        reasoning.append(thinking)
                        if on_thinking is not None:
                            await on_thinking(thinking)
                    if isinstance(message_chunk, AIMessageChunk) and message_chunk.content:
                        piece = message_chunk.content if isinstance(message_chunk.content, str) else ""
                        if piece:
                            deltas.append(piece)
                            if on_delta is not None:
                                await on_delta(piece)
                elif mode == "values":
                    result = chunk
            if result is None:
                raise RuntimeError("agent stream ended without final state")
            result["messages"] = result.get("messages", [])
            tool_outputs = _tool_outputs(result, known_ids)
            await _audit_tool_calls(db, session, principal, tool_log.get() or [])

            info = _interrupt_info(result)
            if info:
                approval = ApprovalRow(
                    tenant_id=principal.tenant_id, user_id=principal.user_id,
                    session_id=session.id, kind=info["kind"], command=info["command"],
                    payload={"actions": info["actions"]},
                )
                db.add(approval)
                await db.commit()
                await add_audit(
                    db, tenant_id=principal.tenant_id, user_id=principal.user_id,
                    session_id=session.id, event_type="approval.requested",
                    payload={
                        "approval_id": approval.id, "kind": info["kind"],
                        "command": info["command"], "actions": info["actions"],
                    },
                )
                await add_message(
                    db, tenant_id=principal.tenant_id, session_id=session.id,
                    role="system",
                    content=info["command"] or info["actions"][0]["name"] if info["actions"] else "工具调用待审批",
                    payload={
                        "approval_id": approval.id, "kind": info["kind"],
                        "actions": info["actions"],
                    },
                )
                for output in tool_outputs:
                    await add_message(
                        db, tenant_id=principal.tenant_id, session_id=session.id,
                        role="tool", content=output["output"],
                        payload={"name": output["name"], "args": output["args"],
                                 "tool_call_id": output["tool_call_id"]},
                    )
                return RunResult(
                    status="awaiting_approval", approval_id=approval.id,
                    command=info["command"] or None, tool_outputs=tool_outputs,
                    deltas=deltas, actions=info["actions"],
                )

            await add_audit(
                db, tenant_id=principal.tenant_id, user_id=principal.user_id,
                session_id=session.id, event_type="run.completed",
                payload={"text": _final_text(result)},
            )
            for output in tool_outputs:
                await add_message(
                    db, tenant_id=principal.tenant_id, session_id=session.id,
                    role="tool", content=output["output"],
                    payload={"name": output["name"], "args": output["args"],
                             "tool_call_id": output["tool_call_id"]},
                )
            thinking = "".join(reasoning)
            await add_message(
                db, tenant_id=principal.tenant_id, session_id=session.id,
                role="assistant", content=_final_text(result),
                payload={"reasoning": thinking} if thinking else None,
            )
            return RunResult(
                status="completed", text=_final_text(result), tool_outputs=tool_outputs,
                deltas=deltas,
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
    await add_message(
        db, tenant_id=principal.tenant_id, session_id=approval.session_id,
        role="system",
        content=f"审批已{'批准' if decision == 'approve' else '拒绝'}",
        payload={
            "approval_id": approval.id, "decision": decision,
            "kind": approval.kind,
            "actions": (approval.payload or {}).get("actions") or [],
        },
    )

    result = await db.execute(
        select(SessionRow).where(
            SessionRow.id == approval.session_id, SessionRow.tenant_id == principal.tenant_id
        )
    )
    session = result.scalar_one()
    token = tool_log.set([])
    try:
        actions = (approval.payload or {}).get("actions") or []
        resume_value = (
            {"decisions": [{"type": decision} for _ in actions]}
            if approval.kind == "tool" else decision
        )
        async with connector_tools(principal, db) as (tools, risky):
            interrupt_on = {
                name: {"allowed_decisions": ["approve", "reject"]} for name in risky
            }
            agent = build_agent(principal, tools=tools, interrupt_on=interrupt_on)
            config = {"configurable": {"thread_id": session.id}}
            known_ids = await _existing_tool_ids(agent, config)
            resumed = await agent.ainvoke(
                Command(resume=resume_value),
                config=config,
            )
            await _audit_tool_calls(db, session, principal, tool_log.get() or [])
            text = _final_text(resumed)
            await add_audit(
                db, tenant_id=principal.tenant_id, user_id=principal.user_id,
                session_id=session.id, event_type="run.completed",
                payload={"text": text, "after_approval": approval.id},
            )
            for output in _tool_outputs(resumed, known_ids):
                await add_message(
                    db, tenant_id=principal.tenant_id, session_id=session.id,
                    role="tool", content=output["output"],
                    payload={"name": output["name"], "args": output["args"],
                             "tool_call_id": output["tool_call_id"]},
                )
            resumed_thinking = "".join(
                m.additional_kwargs.get("reasoning_content") or ""
                for m in resumed.get("messages", [])
                if hasattr(m, "additional_kwargs")
            )
            await add_message(
                db, tenant_id=principal.tenant_id, session_id=session.id,
                role="assistant", content=text,
                payload={"reasoning": resumed_thinking} if resumed_thinking else None,
            )
            return RunResult(
                status="completed", text=text,
                tool_outputs=_tool_outputs(resumed, known_ids),
            )
    finally:
        tool_log.reset(token)
