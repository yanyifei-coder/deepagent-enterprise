import asyncio
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    select,
    text,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from .config import get_settings

# Windows' default Proactor loop cannot run psycopg async connections; the
# selector loop works on every platform.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


class Base(DeclarativeBase):
    pass


class SessionRow(Base):
    __tablename__ = "sessions"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String, index=True)
    user_id: Mapped[str] = mapped_column(String, index=True)
    title: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class MessageRow(Base):
    __tablename__ = "messages"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String, index=True)
    session_id: Mapped[str] = mapped_column(String, index=True)
    role: Mapped[str] = mapped_column(String)  # user | assistant | tool | system
    content: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)  # tool outputs, approval refs
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String, index=True)
    user_id: Mapped[str] = mapped_column(String, index=True)
    session_id: Mapped[str | None] = mapped_column(String, index=True, default=None)
    event_type: Mapped[str] = mapped_column(String, index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class ApprovalRow(Base):
    __tablename__ = "approvals"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String, index=True)
    user_id: Mapped[str] = mapped_column(String, index=True)
    session_id: Mapped[str] = mapped_column(String, index=True)
    command: Mapped[str] = mapped_column(String, default="")
    kind: Mapped[str] = mapped_column(String, default="command", index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String, default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class MemberRow(Base):
    __tablename__ = "members"
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", name="uq_member_tenant_user"),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String, index=True)
    user_id: Mapped[str] = mapped_column(String, index=True)
    role: Mapped[str] = mapped_column(String, default="member", index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class ModelConfig(Base):
    __tablename__ = "model_configs"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String, index=True)
    model: Mapped[str] = mapped_column(String)  # e.g. openai:glm-5.3-flash
    base_url: Mapped[str | None] = mapped_column(String, default=None)
    api_key_encrypted: Mapped[str | None] = mapped_column(String, default=None)
    updated_by: Mapped[str | None] = mapped_column(String, default=None)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class SkillPackage(Base):
    __tablename__ = "skill_packages"
    __table_args__ = (UniqueConstraint("tenant_id", "owner_user_id", "name",
                                       name="uq_skill_tenant_owner_name"),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String, index=True)
    name: Mapped[str] = mapped_column(String, index=True)
    description: Mapped[str] = mapped_column(String)
    visibility: Mapped[str] = mapped_column(String, default="shared")  # shared | personal
    owner_user_id: Mapped[str | None] = mapped_column(String, index=True, default=None)
    status: Mapped[str] = mapped_column(String, default="draft", index=True)
    version: Mapped[int] = mapped_column(default=1)
    content_hash: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class SkillFile(Base):
    __tablename__ = "skill_files"
    __table_args__ = (UniqueConstraint("package_id", "path", name="uq_skill_file_path"),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid4()))
    package_id: Mapped[str] = mapped_column(String, index=True)
    path: Mapped[str] = mapped_column(String)
    content: Mapped[str] = mapped_column(Text)


class McpConnector(Base):
    __tablename__ = "mcp_connectors"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_mcp_tenant_name"),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String, index=True)
    name: Mapped[str] = mapped_column(String, index=True)
    url: Mapped[str] = mapped_column(String)
    auth_mode: Mapped[str] = mapped_column(String, default="none")
    client_id_registered: Mapped[str | None] = mapped_column(String, default=None)
    scopes: Mapped[list] = mapped_column(JSON, default=list)
    tool_allowlist: Mapped[list] = mapped_column(JSON, default=list)
    risk_tools: Mapped[list] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class McpGrant(Base):
    __tablename__ = "mcp_grants"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "connector_id", name="uq_mcp_grant"),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String, index=True)
    user_id: Mapped[str] = mapped_column(String, index=True)
    connector_id: Mapped[str] = mapped_column(String, index=True)
    access_token: Mapped[str] = mapped_column(Text)
    refresh_token: Mapped[str | None] = mapped_column(Text, default=None)
    scope: Mapped[str] = mapped_column(String, default="")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


def _engine():
    url = get_settings().database_url
    if url.startswith("sqlite+aiosqlite:///./"):
        Path(url.removeprefix("sqlite+aiosqlite:///./")).parent.mkdir(parents=True, exist_ok=True)
    return create_async_engine(url, future=True)


def _sync_engine():
    url = get_settings().database_url.replace("sqlite+aiosqlite://", "sqlite://")
    return create_engine(url, future=True)


engine = _engine()
SessionFactory = async_sessionmaker(engine, expire_on_commit=False)
sync_engine = _sync_engine()
SyncSessionFactory = sessionmaker(sync_engine, expire_on_commit=False)


@event.listens_for(Session, "after_begin")
def _set_tenant_rls(session, transaction, connection):
    """Inject app.tenant_id and drop superuser rights per transaction.

    The app may connect as a superuser (e.g. the Docker bootstrap user), which
    silently bypasses RLS. Switching to the non-superuser harness_app role for
    tenant-scoped transactions keeps row-level security effective.
    """
    tenant_id = session.info.get("tenant_id")
    if tenant_id and not get_settings().database_url.startswith("sqlite"):
        connection.exec_driver_sql(
            "SELECT set_config('app.tenant_id', %s, true)", (tenant_id,)
        )
        connection.exec_driver_sql("SET LOCAL role = 'harness_app'")


@asynccontextmanager
async def tenant_db(principal):
    """Session bound to one tenant; RLS enforces isolation on Postgres."""
    async with SessionFactory() as db:
        db.info["tenant_id"] = principal.tenant_id
        yield db


RLS_TABLES = [
    "sessions",
    "audit_events",
    "approvals",
    "members",
    "skill_packages",
    "mcp_connectors",
    "mcp_grants",
    "model_configs",
]

def _policy_sql(table: str) -> str:
    tenant_check = "tenant_id = current_setting('app.tenant_id', true)"
    bypass = "current_setting('app.bypass_rls', true) = 'on'"
    if table == "skill_files":
        tenant_check = (
            "EXISTS (SELECT 1 FROM skill_packages sp WHERE sp.id = skill_files.package_id"
            " AND sp.tenant_id = current_setting('app.tenant_id', true))"
        )
    using = f"({tenant_check} OR {bypass})"
    return (
        f"CREATE POLICY tenant_isolation ON {table} "
        f"USING {using} WITH CHECK {using}"
    )


async def apply_rls() -> None:
    """Enable FORCE row-level security on Postgres business tables."""
    if get_settings().database_url.startswith("sqlite"):
        return
    async with engine.begin() as conn:
        await conn.execute(text(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'harness_app')"
            " THEN CREATE ROLE harness_app NOSUPERUSER NOBYPASSRLS NOLOGIN; END IF; END $$;"
        ))
        await conn.execute(text("GRANT USAGE ON SCHEMA public TO harness_app"))
        await conn.execute(text(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO harness_app"
        ))
        for table in [*RLS_TABLES, "skill_files"]:
            await conn.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
            await conn.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
            await conn.execute(text(f"DROP POLICY IF EXISTS tenant_isolation ON {table}"))
            await conn.execute(text(_policy_sql(table)))


@asynccontextmanager
async def lifespan(_app):
    from .harness import init_checkpointer, shutdown_checkpointer

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await apply_rls()
    await init_checkpointer()
    try:
        yield
    finally:
        await shutdown_checkpointer()
        await engine.dispose()
        sync_engine.dispose()


async def add_audit(
    db: AsyncSession, *, tenant_id: str, user_id: str, event_type: str,
    session_id: str | None = None, payload: dict | None = None,
) -> None:
    db.add(AuditEvent(
        tenant_id=tenant_id, user_id=user_id, session_id=session_id,
        event_type=event_type, payload=payload or {},
    ))
    await db.commit()


async def add_message(
    db: AsyncSession, *, tenant_id: str, session_id: str, role: str,
    content: str, payload: dict | None = None,
) -> MessageRow:
    message = MessageRow(
        tenant_id=tenant_id, session_id=session_id, role=role,
        content=content, payload=payload or {},
    )
    db.add(message)
    await db.commit()
    return message


async def list_messages(db: AsyncSession, tenant_id: str, session_id: str,
                        limit: int = 500) -> list[MessageRow]:
    result = await db.execute(
        select(MessageRow)
        .where(MessageRow.tenant_id == tenant_id, MessageRow.session_id == session_id)
        .order_by(MessageRow.created_at)
        .limit(limit)
    )
    return list(result.scalars())


async def list_audit(db: AsyncSession, tenant_id: str, limit: int = 100) -> list[AuditEvent]:
    result = await db.execute(
        select(AuditEvent).where(AuditEvent.tenant_id == tenant_id)
        .order_by(AuditEvent.created_at.desc()).limit(limit)
    )
    return list(result.scalars())
