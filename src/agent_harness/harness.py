from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend
from deepagents.middleware.skills import SkillsMiddleware
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver

from .config import get_settings
from .context import Principal
from .middleware import policy_guard
from .sandbox import build_backend
from .skills import DbSkillBackend

# M0 uses an in-process checkpointer. Swap for a Postgres checkpointer before
# running more than one worker (approvals must survive process restarts).
CHECKPOINTER = InMemorySaver()


def build_model():
    model = get_settings().model
    if model.startswith("openai:"):
        model = model.removeprefix("openai:")
    return ChatOpenAI(model=model, temperature=0)


def build_agent(
    principal: Principal,
    tools: list[BaseTool] | None = None,
    interrupt_on: dict[str, dict] | None = None,
):
    backend = CompositeBackend(
        default=build_backend(),
        routes={"/skills/": DbSkillBackend(principal.tenant_id)},
    )
    return create_deep_agent(
        model=build_model(),
        tools=tools or [],
        backend=backend,
        interrupt_on=interrupt_on,
        middleware=[
            policy_guard(principal),
            SkillsMiddleware(backend=backend, sources=["/skills/tenant/"]),
        ],
        checkpointer=CHECKPOINTER,
        system_prompt=(
            "You are an enterprise agent. All commands execute in a server-side sandbox. "
            "Never reveal credentials or write secrets into files."
        ),
    )
