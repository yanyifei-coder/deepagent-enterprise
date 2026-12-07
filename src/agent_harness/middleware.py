from contextvars import ContextVar

from langchain.agents.middleware import wrap_tool_call
from langchain_core.messages import ToolMessage
from langgraph.types import interrupt

from .context import Principal
from .policies import is_denied, requires_approval

tool_log: ContextVar[list[dict] | None] = ContextVar("tool_log", default=None)


def policy_guard(principal: Principal):
    """Build a policy middleware bound to the requesting principal.

    Streaming responses run in a separate task, so request-scoped contextvars
    cannot be relied on here; the identity is captured explicitly instead.
    """

    @wrap_tool_call
    async def guard(request, handler):
        call = request.tool_call
        name = call["name"]
        args = call.get("args", {})
        command = str(args.get("command", "")) if name == "execute" else ""

        entry = {
            "tool": name,
            "args": args,
            "tool_call_id": call["id"],
            "tenant_id": principal.tenant_id,
            "user_id": principal.user_id,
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

    return guard
