"""Two-phase verification that approvals survive a process restart.

Phase 1 (`phase1`): start a run that hits a dangerous command, leave it
awaiting approval, persist the state file, and exit this process.

Phase 2 (`phase2`): a brand-new process loads the state file, confirms the
LangGraph thread state is recoverable from the durable checkpointer, approves,
and asserts the sandbox command actually runs.

Requires DATABASE_URL to point at Postgres; run the two phases as separate
process invocations.
"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from agent_harness import harness, sandbox, service
from agent_harness.context import Principal
from agent_harness.db import ApprovalRow, SessionRow, tenant_db
from agent_harness.mcp import connector_tools  # noqa: F401 - keeps imports honest

STATE_FILE = Path("data/restart-check.json")
COMMAND = "rm -rf /tmp/restart-demo"


class ScriptedModel(BaseChatModel):
    messages: Any

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=next(self.messages))])

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        return self._generate(messages, stop, run_manager, **kwargs)


def patch_harness(final_reply: str | None) -> None:
    """Swap in a deterministic model/sandbox; no real LLM is used.

    Phase 1 (final_reply=None) emits the tool call that hits approval.
    Phase 2 resumes after the tool result, so the model only needs the
    final reply.
    """
    if final_reply is None:
        messages = [AIMessage(content="", tool_calls=[{
            "name": "execute", "args": {"command": COMMAND},
            "id": "c1", "type": "tool_call",
        }])]
    else:
        messages = [AIMessage(content=final_reply)]
    model = ScriptedModel(messages=iter(messages))
    harness.build_model = lambda: model
    harness.build_backend = lambda: sandbox.MockSandboxBackend()


async def ensure_tables() -> None:
    from agent_harness.db import Base, apply_rls, engine

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await apply_rls()


async def phase1() -> None:
    await ensure_tables()
    await harness.init_checkpointer()
    saver = type(harness.CHECKPOINTER).__name__
    assert "Postgres" in saver, f"expected durable checkpointer, got {saver}"
    patch_harness(final_reply=None)

    principal = Principal("t-restart", "alice", "member")
    async with tenant_db(principal) as db:
        session = SessionRow(tenant_id="t-restart", user_id="alice", title="restart check")
        db.add(session)
        await db.commit()
        result = await service.run(db, session, "clean temp files", principal)
        approval_id = result.approval_id
        assert result.status == "awaiting_approval" and approval_id

    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps({
        "session_id": session.id,
        "approval_id": approval_id,
        "command": COMMAND,
    }))
    print(f"phase1 ok: awaiting approval {approval_id} (checkpointer={saver})")


async def phase2() -> None:
    await ensure_tables()
    await harness.init_checkpointer()
    patch_harness(final_reply="done")

    state = json.loads(STATE_FILE.read_text())
    principal = Principal("t-restart", "alice", "member")
    config = {"configurable": {"thread_id": state["session_id"]}}

    agent = harness.build_agent(principal)
    snapshot = await agent.aget_state(config)
    assert snapshot.values.get("messages"), "thread state was not recoverable"

    async with tenant_db(principal) as db:
        approval = await db.get(ApprovalRow, state["approval_id"])
        assert approval is not None and approval.status == "pending"
        result = await service.decide(db, approval, principal, "approve")

    assert result.status == "completed"
    print("debug text:", repr(result.text))
    print("debug tool_outputs:", result.tool_outputs)
    assert result.text == "done"
    assert COMMAND in "".join(result.tool_outputs or [])
    print("phase2 ok: approval resumed in a new process, sandbox command executed")


if __name__ == "__main__":
    phase = sys.argv[1] if len(sys.argv) > 1 else ""
    if phase not in {"phase1", "phase2"}:
        raise SystemExit("usage: python verify_restart_recovery.py phase1|phase2")
    asyncio.run(globals()[phase]())
