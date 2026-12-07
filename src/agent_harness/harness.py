from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend
from deepagents.middleware.skills import SkillsMiddleware
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver

from .config import get_settings
from .context import Principal
from .middleware import policy_guard
from .sandbox import build_backend
from .skills import DbSkillBackend, PersonalSkillBackend
from .sync_skills import SkillSandboxSync

# Default is in-process; init_checkpointer() upgrades this to a durable
# Postgres checkpointer when DATABASE_URL points at Postgres.
CHECKPOINTER: BaseCheckpointSaver = InMemorySaver()
_checkpoint_cm = None


def _postgres_conn_string() -> str | None:
    url = get_settings().database_url
    if url.startswith("postgresql+psycopg://"):
        return url.replace("postgresql+psycopg://", "postgresql://", 1)
    if url.startswith("postgresql://"):
        return url
    return None


async def init_checkpointer() -> None:
    """Switch to a durable Postgres checkpointer when configured."""
    global CHECKPOINTER, _checkpoint_cm
    conn = _postgres_conn_string()
    if conn is None:
        return
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    _checkpoint_cm = AsyncPostgresSaver.from_conn_string(conn)
    saver = await _checkpoint_cm.__aenter__()
    await saver.setup()
    CHECKPOINTER = saver


async def shutdown_checkpointer() -> None:
    global CHECKPOINTER, _checkpoint_cm
    if _checkpoint_cm is not None:
        await _checkpoint_cm.__aexit__(None, None, None)
        _checkpoint_cm = None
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
        routes={
            "/skills/shared/": DbSkillBackend(principal.tenant_id, layer="shared"),
            "/skills/personal/": PersonalSkillBackend(
                principal.tenant_id, owner_user_id=principal.user_id
            ),
        },
    )
    return create_deep_agent(
        model=build_model(),
        tools=tools or [],
        backend=backend,
        interrupt_on=interrupt_on,
        middleware=[
            policy_guard(principal),
            SkillsMiddleware(
                backend=backend,
                sources=["/skills/shared/", "/skills/personal/"],
            ),
            SkillSandboxSync(principal, sandbox_backend=backend.default),
        ],
        checkpointer=CHECKPOINTER,
        system_prompt=(
            "You are an enterprise agent. All commands execute in a server-side sandbox. "
            "Never reveal credentials or write secrets into files. Published skill files "
            "are mirrored into /workspace/skills/<name>/ in the sandbox, so scripts "
            "referenced by a skill can be executed with that absolute path. "
            "Personal skills under /skills/personal/ are yours to create and refine."
        ),
    )
