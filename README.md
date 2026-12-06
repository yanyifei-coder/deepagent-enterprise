# Agent Harness (M0)

基于 Python 版 deepagents 的企业级 agent harness 骨架。所有代码在服务端沙箱执行，Harness 进程本身不运行 shell；M0 用 mock 沙箱，切换到 E2B 只需改环境变量。

## 文档

- [设计文档](docs/design.md)：目标架构、竞品基线、多租户、沙箱、Skills、MCP OAuth、管理后台、路线图。
- [M0 与 M1-1 实现说明](docs/m0-implementation.md)：已实现范围、API、数据模型、验证结果与已知边界。
- 参考课程已浅克隆到 `reference/deepagents-in-action/`（已加入 `.gitignore`，不随本项目提交）；章节正文在 `reference/deepagents-in-action/content/`。

## M1-1 进展

已加入管理后台基础 API（`/api/admin/members`、`/api/admin/skills`）和按租户隔离的数据库 Skills 后端；Agent 只能读取已发布的 Skill。也已加入 MCP 连接器注册表、按用户 OAuth 委托、令牌加密存储、工具名前缀和高危工具审批。前端界面、OIDC/SCIM、Postgres RLS 与持久 checkpointer 仍在后续阶段。

## 运行

```bash
uv sync
uv run uvicorn agent_harness.app:app --reload
```

测试：

```bash
uv run pytest -q
```

容器（Postgres + API）：

```bash
docker compose up --build
```

## 最小链路

1. `POST /api/auth/dev-login`（开发态令牌；M1 换成 OIDC）
2. `POST /api/sessions` 创建会话
3. `POST /api/sessions/{id}/runs` 提交任务，SSE 返回 `tool.executed` / `approval.requested` / `run.completed`
4. `POST /api/approvals/{id}/decide` 批准或拒绝危险命令
5. `GET /api/admin/audit` 查看审计（需要 `tenant_admin`、`platform_admin` 或 `auditor` 角色）

## M0 边界

- 租户隔离靠应用层的 `tenant_id` 过滤，M1 会增加 Postgres RLS 作为第二道防线。
- Checkpointer 是进程内的 `InMemorySaver`，多 worker 或重启前必须换成 Postgres checkpointer。
- 管理后台目前只有 API；前端界面和真正的 E2B 沙箱（需要带 KVM 的 Linux 主机）尚未实现。MCP OAuth 已实现，但令牌加密密钥来自开发环境的 `AUTH_SECRET`，生产需换 KMS。

使用自托管 E2B 时：

```bash
uv sync --extra e2b
SANDBOX_MODE=e2b E2B_DOMAIN=http://your-linux-host:3000 uv run uvicorn agent_harness.app:app
```
