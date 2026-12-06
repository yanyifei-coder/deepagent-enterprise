from contextvars import ContextVar

from langchain.agents.middleware import wrap_tool_call
from langchain_core.messages import ToolMessage
from langgraph.types import interrupt

from .context import current_principal
from .policies import is_denied, requires_approval

tool_log: ContextVar[list[dict] | None] = ContextVar("tool_log", default=None)


@wrap_tool_call
async def policy_guard(request, handler):
    call = request.tool_call
    name = call["name"]
    args = call.get("args", {})
    command = str(args.get("command", "")) if name == "execute" else ""

    entry = {
        "tool": name,
        "args": args,
        "tenant_id": getattr(current_principal(), "tenant_id", None),
        "user_id": getattr(current_principal(), "user_id", None),
    }
    log = tool_log.get()
    if log is not None:
        log.append(entry)

    if command and is_denied(command):
        entry["decision"] = "denied"
        return ToolMessage(content="command blocked by policy", tool_call_id=call["id"])

    if command and requires_approval(command):
        decision = interrupt({
            "kind": "command_approval",
            "command": command,
            "tenant_id": entry["tenant_id"],
            "user_id": entry["user_id"],
        })
        entry["decision"] = decision
        if decision != "approve":
            return ToolMessage(content="command rejected by reviewer", tool_call_id=call["id"])

    return await handler(request)
