# Agent Harness

基于 Python 版 deepagents 的企业级 agent harness 骨架。所有代码在服务端沙箱执行，Harness 进程本身不运行 shell；M0 用 mock 沙箱，切换到 E2B 只需改环境变量。

## 文档

- [设计文档](docs/design.md)：目标架构、竞品基线、多租户、沙箱、Skills、MCP OAuth、管理后台、路线图。
- [实现说明（M0 / M1-1 / M1-2 / M1-3）](docs/m0-implementation.md)：已实现范围、API、数据模型、验证结果与已知边界。
- 参考课程已浅克隆到 `reference/deepagents-in-action/`（已加入 `.gitignore`，不随本项目提交）；章节正文在 `reference/deepagents-in-action/content/`。

## 已实现进展

- M0：租户上下文、会话 API、服务端沙箱、命令审批、审计、SSE。
- M1-1：管理后台基础 API（成员、Skills）和按租户隔离的数据库 Skills 后端；Agent 只能读取已发布的 Skill。
- M1-2：MCP 连接器注册表、按用户 OAuth 委托、令牌加密存储、工具名前缀和高危工具审批。
- M1-3：Next.js + shadcn/ui 前端工作台与管理后台（会话、SSE 对话、审批、连接器、Skills、成员、审计）。
- M1-4：持久 checkpointer——`DATABASE_URL` 指向 Postgres 时自动切换 `AsyncPostgresSaver`，审批可跨进程恢复（已用两阶段脚本在独立进程间实测）；SQLite 保持内存回退。
- M1-5：Postgres RLS——业务表 FORCE 行级安全，事务开始注入租户并降权到非超管角色，跨租户查询有专项断言。
- M1-6：OIDC 企业登录——授权码 + PKCE + JWKS 验签，claims 映射租户/角色，`AUTH_MODE=dev|oidc` 切换。
- M2-1：Docker 沙箱——`SANDBOX_MODE=docker`，每次执行在一次性容器内（网络隔离、自动清理），本机即可获得与 E2B 等价的隔离语义；E2B 适配器保留。
- M2-2：会话历史持久化——每次运行的 prompt/工具输出/审批/回复落库，`GET /api/sessions/{id}/messages` 回放，前端刷新不再丢消息。
- M2-3：Skill 规范校验（SKILL.md frontmatter 按Agent Skills 规范 + 正文预算）与沙箱脚本挂载（已发布 Skill 文件运行前镜像进沙箱，可直接执行）。
- M2-4：共享 + 个人 Skill 分层——共享库管理员只读维护，个人层每用户可写、Agent 可沉淀，同名时个人版覆盖共享版（last-wins）。
- M2-5/6：MCP 互通契约测试固化（可 CI）、审批面板详情、docker-compose 三件套（含 Docker 沙箱模式）与 GitHub Actions CI。

SCIM 用户同步、SaaS 每租户 IdP 配置仍在后续阶段。

## 运行

```bash
uv sync
uv run uvicorn agent_harness.app:app --reload
```

测试：

```bash
uv run pytest -q
```

前端（Next.js，需先启动上面的 API）：

```bash
cd web
npm install
npm run dev
```

访问 `http://localhost:3000`，用开发态登录进入。`/api` 请求由 Next 代理到 `http://127.0.0.1:8000`。

容器（Postgres + API + 前端）：

```bash
docker compose up --build
```

- 访问 `http://localhost:3000`（Next dev）或直连 API `http://localhost:8000/docs`。
- Docker 沙箱：`SANDBOX_MODE=docker docker compose up --build`。需要挂载宿主 Docker 引擎（compose 里 `DOCKER_SOCK_MOUNT=/var/run/docker.sock`，Windows 默认已配置）；注意挂载 docker.sock 等于授予容器宿主级权限，仅限可信环境。
- CI：GitHub Actions 自动跑后端 ruff + pytest 与前端构建（`.github/workflows/ci.yml`）。

## 最小链路

1. `POST /api/auth/dev-login`（开发态令牌；M1 换成 OIDC）
2. `POST /api/sessions` 创建会话
3. `POST /api/sessions/{id}/runs` 提交任务，SSE 返回 `tool.executed` / `approval.requested` / `run.completed`
4. `POST /api/approvals/{id}/decide` 批准或拒绝危险命令
5. `GET /api/admin/audit` 查看审计（需要 `tenant_admin`、`platform_admin` 或 `auditor` 角色）

## M0 边界

- 租户隔离：应用层过滤 + Postgres RLS 双重防线（M1-5 已实现）；SQLite 开发态仅应用层过滤。
- Checkpointer：Postgres 时为持久 `AsyncPostgresSaver`（审批可跨进程恢复），SQLite 时为进程内内存回退。
- 前端是开发态工作台，消息历史已持久化并支持刷新恢复；真正的 E2B 沙箱（需要带 KVM 的 Linux 主机）尚未实现。MCP OAuth 令牌加密密钥来自开发环境的 `AUTH_SECRET`，生产需换 KMS。

使用自托管 E2B 时：

```bash
uv sync --extra e2b
SANDBOX_MODE=e2b E2B_DOMAIN=http://your-linux-host:3000 uv run uvicorn agent_harness.app:app
```

使用本机 Docker 沙箱（无需 Linux 主机或 API Key）：

```bash
uv sync --extra docker
SANDBOX_MODE=docker uv run uvicorn agent_harness.app:app
```
