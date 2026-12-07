from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend
from deepagents.middleware.skills import SkillsMiddleware
from langchain_core.tools import BaseTool
from langchain_deepseek import ChatDeepSeek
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


def build_model(tenant_id: str | None = None):
    """Build the chat model; tenant DB config overrides env settings.

    Falls back to env (MODEL / OPENAI_API_KEY / OPENAI_BASE_URL) when the
    tenant has no stored config.
    """
    settings = get_settings()
    model = settings.model
    api_key = settings.openai_api_key
    base_url = settings.openai_base_url

    if tenant_id:
        from .db import ModelConfig, SyncSessionFactory
        from .security import decrypt_secret

        with SyncSessionFactory() as db:
            row = db.query(ModelConfig).filter_by(tenant_id=tenant_id).first()
            if row is not None:
                model = row.model
                base_url = row.base_url or base_url
                if row.api_key_encrypted:
                    api_key = decrypt_secret(row.api_key_encrypted)

    if model.startswith("openai:"):
        model = model.removeprefix("openai:")
    kwargs: dict = {"model": model, "temperature": 0}
    if api_key:
        kwargs["api_key"] = api_key
    if base_url:
        kwargs["api_base"] = base_url
    # ChatDeepSeek（OpenAI 兼容）保留第三方模型的 reasoning_content 思考字段，
    # 供前端 thinking 折叠面板显示；ChatOpenAI 会丢弃非标字段。
    return ChatDeepSeek(**kwargs)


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
        model=build_model(tenant_id=principal.tenant_id),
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
