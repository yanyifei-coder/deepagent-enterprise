# M0、M1-1 至 M1-6 与 M2 实现说明

> 本文只描述当前仓库里已经实现的内容。目标架构见 [设计文档](design.md)。

## 1. 环境与版本

- Python 3.13（由 `uv` 创建，项目要求 `>=3.12`）。
- `uv.lock` 锁定的关键版本：deepagents 0.7.44、langchain 1.5.2、langgraph 1.2.25、fastapi 0.165.2、sqlalchemy 2.1.10。
- 默认 `SANDBOX_MODE=mock`；E2B 为可选依赖（`uv sync --extra e2b`）。
- 默认数据库 `sqlite+aiosqlite:///./data/harness.db`；`docker-compose.yml` 提供 Postgres。

## 2. 文件职责

| 路径 | 职责 |
| --- | --- |
| `src/agent_harness/app.py` | FastAPI 路由、SSE 事件、管理员角色校验、成员/Skills/MCP 管理 API |
| `src/agent_harness/service.py` | 运行 Agent、加载 MCP 工具、处理两类审批中断、恢复与审计 |
| `src/agent_harness/harness.py` | deepagents Agent 工厂、模型、MCP 工具与 checkpointer 装配 |
| `src/agent_harness/middleware.py` | 工具调用层的策略拦截与审批中断 |
| `src/agent_harness/policies.py` | 需审批/直接拒绝的命令规则 |
| `src/agent_harness/sandbox.py` | mock 沙箱、E2B 适配器、后端工厂 |
| `src/agent_harness/db.py` | SQLAlchemy 模型、审计/会话工具函数、同步会话工厂 |
| `src/agent_harness/skills.py` | 租户级只读 Skills 后端（实现 deepagents 后端协议） |
| `src/agent_harness/mcp.py` | OAuth 发现/PKCE、令牌加解密、远程 MCP 工具加载与前缀 |
| `src/agent_harness/oidc.py` | OIDC 发现/PKCE/JWKS 验签、claims 映射、开通校验 |
| `src/agent_harness/security.py` | 开发态 HMAC 令牌签发与校验 |
| `src/agent_harness/context.py` | 租户上下文 `contextvar` |
| `src/agent_harness/config.py` | 环境变量配置 |
| `tests/test_m0.py` | M0 端到端测试 |
| `tests/test_m1_skills.py` | 成员权限、Skills 发布流程与租户隔离测试 |
| `tests/test_m1_mcp.py` | MCP 注册表、OAuth 回调、令牌加密、工具前缀与审批测试 |
| `docker-compose.yml` / `Dockerfile` | Postgres + API 容器编排 |
| `web/src/app/page.tsx` | Next.js 登录入口与工作台/管理后台 Tabs |
| `web/src/components/workbench.tsx` | 会话列表、SSE 对话、审批面板 |
| `web/src/components/admin-console.tsx` | 连接器、Skills、成员、审计管理页 |
| `web/src/lib/api.ts` | API 客户端与 SSE 解析 |
| `README.md` | 快速开始与已知边界 |

## 3. API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查 |
| POST | `/api/auth/dev-login` | 开发态登录，签发令牌 |
| GET | `/api/me` | 返回当前身份 |
| POST | `/api/sessions` | 创建会话 |
| GET | `/api/sessions` | 列出当前租户/用户的会话 |
| POST | `/api/sessions/{id}/runs` | 提交任务，返回 SSE 事件流 |
| GET | `/api/sessions/{id}/audit` | 该会话的审计事件 |
| GET | `/api/approvals` | 当前租户待审批命令 |
| POST | `/api/approvals/{id}/decide` | 审批（`approve` / `reject`）并恢复运行 |
| GET | `/api/admin/audit` | 租户审计日志，需 `tenant_admin`、`platform_admin` 或 `auditor` |
| GET / POST | `/api/admin/members` | 成员列表 / 角色设置（写操作需 `tenant_admin` 或 `platform_admin`） |
| GET / POST | `/api/admin/skills` | Skill 包列表 / 新建（写操作需管理员角色） |
| GET | `/api/admin/skills/{id}` | Skill 包详情与文件内容 |
| POST | `/api/admin/skills/{id}/publish` | 发布，版本号递增 |
| POST | `/api/admin/skills/{id}/unpublish` | 撤回为草稿 |
| GET / POST | `/api/admin/mcp/connectors` | 连接器列表 / 注册（仅管理员） |
| PATCH | `/api/admin/mcp/connectors/{id}` | 启用或停用连接器 |
| GET | `/api/mcp/connectors` | 成员可见的连接器及授权状态 |
| POST | `/api/mcp/connectors/{id}/authorize` | 生成带 PKCE 的 OAuth 授权 URL |
| GET | `/api/mcp/oauth/callback` | OAuth 回调，换取并加密存储令牌 |
| POST | `/api/mcp/connectors/{id}/disconnect` | 撤销当前用户的授权 |
| GET | `/api/auth/config` | 登录方式配置（`AUTH_MODE` 与 SSO 是否启用） |
| GET | `/api/auth/oidc/login` | 发起 OIDC 登录（302 到 IdP，PKCE + state + nonce） |
| GET | `/api/auth/oidc/callback` | OIDC 回调：换令牌、JWKS 验签、映射并校验开通状态 |
| POST | `/api/auth/oidc/complete` | 前端用一次性登录码换取会话令牌 |

SSE 事件：`run.started`、`tool.executed`、`approval.requested`、`run.completed`、`error`。事件粒度是工具调用与运行状态，不是逐 token 输出。

## 4. 数据模型

| 表 | 主要字段 |
| --- | --- |
| `sessions` | `id`、`tenant_id`、`user_id`、`title`、`created_at` |
| `audit_events` | `id`、`tenant_id`、`user_id`、`session_id`、`event_type`、`payload`(JSON)、`created_at` |
| `approvals` | `id`、`tenant_id`、`user_id`、`session_id`、`command`、`kind`(`command`/`tool`)、`payload`(JSON)、`status`、`created_at` |
| `members` | `id`、`tenant_id`、`user_id`、`role`、`created_at`，租户+用户唯一 |
| `skill_packages` | `id`、`tenant_id`、`name`、`description`、`visibility`、`status`、`version`、`content_hash` |
| `skill_files` | `id`、`package_id`、`path`、`content`，包+路径唯一 |
| `mcp_connectors` | `id`、`tenant_id`、`name`、`url`、`auth_mode`、`scopes`、`tool_allowlist`、`risk_tools`、`enabled` |
| `mcp_grants` | `id`、`tenant_id`、`user_id`、`connector_id`、`access_token`(密文)、`refresh_token`(密文)、`scope`、`expires_at` |

审计事件类型：`auth.login`、`session.created`、`run.started`、`tool.call`、`approval.requested`、`approval.decided`、`run.completed`、`admin.member.upsert`、`admin.skill.created`、`admin.skill.status`、`admin.mcp_connector.created`、`admin.mcp_connector.toggled`、`mcp.oauth.started`、`mcp.oauth.connected`、`mcp.oauth.disconnected`。应用只追加，不提供改写接口。

## 5. 执行链路

普通任务：

```
登录 → 建会话 → POST /runs → 策略中间件放行 → 沙箱后端 execute()
     → 工具结果写入审计 → SSE run.completed
```

危险命令：

```
登录 → 建会话 → POST /runs → 命中审批规则 → interrupt()
     → 审批记录落库 → SSE approval.requested
     → POST /approvals/{id}/decide → Command(resume)
     → 批准后执行沙箱命令 → SSE/JSON 返回最终结果
```

策略规则（`policies.py`）：

- 需审批：`rm -rf`、`sudo`、`chmod 777`、`dd if=`、`git push --force`、`kubectl/helm delete`、`curl -d` / `wget --post`。
- 直接拒绝：访问云元数据地址、`cat .env`、读取私钥或 AWS 凭证。

mock 沙箱只返回确定性输出，不调用任何本地 shell。测试把 `subprocess.run` 和 `subprocess.Popen` 替换成抛异常的桩，验证 Harness 没有启动本地进程。

## 6. 验证

```bash
uv run pytest -q
uv run ruff check src tests
```

2026-12-06 结果：SQLite `11 passed`（RLS 测试按设计跳过）；Postgres `12 passed`（含越权断言）；ruff `All checks passed!`。Postgres 冒烟使用一次性 `postgres:16` 容器（端口 55432、独立测试库），验证后已删除。

M0 测试项：

1. `test_harness_never_starts_local_subprocess` — 沙箱执行与本地无进程。
2. `test_dangerous_command_requires_approval_and_is_audited` — 审批、恢复与审计。
3. `test_tenant_isolation` — 跨租户会话与审批不可见，审计只含本租户。
4. `test_admin_route_requires_role` — 管理接口角色校验。
5. `test_denied_command_is_blocked` — 禁止规则不进入沙箱、不产生审批。

M1-1 测试项：

6. `test_skill_publish_flow_controls_agent_visibility` — 草稿不可见、发布后 Agent 可读取、撤回后不可见。
7. `test_skill_backend_is_tenant_scoped_and_read_only` — 跨租户不可见、运行时只读。
8. `test_member_management_requires_admin_role` — 成员接口角色校验与审计。

M1-2 测试项：

9. `test_connector_registry_is_tenant_scoped` — 连接器跨租户不可见、拒绝 localhost 地址。
10. `test_oauth_authorize_callback_and_encrypted_storage` — PKCE 授权 URL、回调换令牌、加密存储与篡改 state 拒绝。
11. `test_prefixed_tool_requires_approval_and_executes` — 带前缀工具触发 `interrupt_on` 审批并恢复执行。

## 7. M1-1 增量实现

- `DbSkillBackend` 实现 deepagents 的后端协议，`CompositeBackend` 把 `/skills/` 路由到它；技能源路径为 `/skills/tenant/`，目录结构是 `/tenant/<skill-name>/SKILL.md`。
- 只有 `status=published` 且 `tenant_id` 匹配的技能对 Agent 可见；写、编辑、删除、上传在运行时一律返回只读错误。
- Agent 通过 `SkillsMiddleware` 发现技能元数据，通过 `read_file` 读取完整 `SKILL.md`；脚本仍需物化到沙箱只读目录（尚未实现）。
- 管理 API 支持成员角色设置、Skill 包新建、发布、撤回，所有操作写审计。
- 身份显式绑定：`StreamingResponse` 在独立任务中运行，请求级 `contextvar` 不会传播，因此 `build_agent(principal)` 把租户/用户显式传给 Skills 后端和策略中间件。
- SSE 只推送本轮新增的工具结果，避免把同一 thread 的历史工具消息重复发给前端。

## 8. M1-2 增量实现

- 连接器只允许 `http(s)` 远程地址，显式拒绝 localhost；不提供 stdio 配置，Harness 不会拉起本地子进程。
- OAuth 按用户委托：授权码 + PKCE(S256) + `resource` 参数；遵循 RFC 9728 / RFC 8414 做端点发现，失败时回退到 `/authorize`、`/token`。
- 令牌用 Fernet 加密后入库，密钥由 `AUTH_SECRET` 派生；管理员可停用连接器、成员可撤销自己的授权，但任何接口都不返回令牌明文。
- 工具加载走 `fastmcp.Client` + `MCPAdapter`，按 `tool_allowlist` 过滤，并为工具名加 `<connector>_` 前缀；`risk_tools` 中的工具通过 `interrupt_on` 走标准 HITL 审批。
- 审批表现为两类：`kind=command`（自研命令策略，`Command(resume="approve")`）与 `kind=tool`（标准 HITL，`Command(resume={"decisions": ...})`）；同一批工具审批共用一条记录，批准/拒绝会应用到该批全部动作。
- 运行时才拿令牌：每次运行通过 `connector_tools()` 上下文加载工具，结束时关闭 MCP 客户端；令牌不进入提示词或沙箱。

## 9. 已知边界与升级方向

| 边界 | 升级方向 |
| --- | --- |
| `InMemorySaver` 仅进程内有效 | 已在 M1-4 实现自动切换 Postgres checkpointer；SQLite 仍回退内存 |
| 租户隔离曾只在应用层 | 已在 M1-5 实现 Postgres RLS（FORCE + `app.tenant_id` + 事务内降权角色） |
| 默认 SQLite、租户隔离只在应用层 | Postgres + RLS |
| 开发态 HMAC 令牌 | OIDC/SAML + SCIM |
| mock 沙箱返回固定输出 | 接 E2B Embed 真沙箱 |
| SSE 是步骤级事件 | Event Streaming v3（typed projections，支持 token/子 Agent/工具事件） |
| 无前端页面；管理后台只有 API 没有 UI | React + shadcn/ui（M1 剩余） |
| MCP OAuth 令牌密钥来自 `AUTH_SECRET`，不是 KMS | 生产换 KMS / BYOK |
| 工具审批批量只支持整批同一决策 | 前端逐条审批 |
| Skill 脚本未物化到沙箱 | M1 剩余 |
| 会话列表/接口未按项目分层，无配额和成本看板 | M1/M2 |
| `docker compose` 编排未在本机实测 | 部署前跑通并补冒烟测试 |

最初口头描述的 M0 曾包含“Skills 数据库后端”，实际在 M1-1 才实现，文档已按当前代码更新。

## 10. 接入 E2B

E2B Embed 需要 Linux x86-64/arm64 主机、KVM 与 `/dev/net/tun`、Docker Engine 27+、Compose 2.24+，建议 12 GiB 内存与 20 GiB 磁盘。Windows 开发机不能直接跑。

```bash
uv sync --extra e2b
SANDBOX_MODE=e2b E2B_DOMAIN=http://your-linux-host:3000 uv run uvicorn agent_harness.app:app
```

`E2BSandboxBackend` 采用懒加载方式导入 `e2b`，未安装时给出明确错误。该适配器尚未连接真实 E2B 实例验证，接入后需补一组集成测试（创建、执行命令、暂停恢复、并发创建、回收）。

## 11. M1-3 前端工作台

- 技术栈：Next.js 16 App Router、React、TypeScript、Tailwind 4、shadcn/ui（4.x，基于 Base UI）；未使用 Vite/Ant Design。
- 运行：`cd web && npm install && npm run dev`；`/api/:path*` 由 Next rewrites 代理到 `http://127.0.0.1:8000`，可用 `API_BASE_URL` 覆盖。
- 登录：开发态 `POST /api/auth/dev-login`，令牌存浏览器 `localStorage`；启动时用 `/api/me` 恢复身份。
- 工作台：会话列表与新建、`POST /api/sessions/{id}/runs` 的 SSE 解析（`run.started`/`tool.executed`/`approval.requested`/`run.completed`）、待审批列表与批准/拒绝。
- 管理页：连接器注册/启停与成员授权入口（OAuth 同意页弹窗）、Skills 新建/发布/撤回、成员角色设置、审计日志表格。
- 新版 shadcn 的 `DialogTrigger` 使用 `render={<Button .../>}`，不是 Radix 的 `asChild`；`Select.onValueChange` 返回 `string | null`，已做空值兜底。
- 验证：`npm run build` 通过（Next 16.5.0，Turbopack）；启动后端与 Next 开发服务器后，`/api/health` 直连和经前端代理均返回 `{"status":"ok"}`，首页返回 200。测试服务器已停止。
- 边界：消息历史只存在浏览器当前页面，刷新后不恢复；OAuth 同意页在弹窗中打开，回调在后端完成；尚未做移动端深度适配与长期会话持久化。

## 12. M1-4 持久 checkpointer

- 依赖新增 `langgraph-checkpoint-postgres`；`DATABASE_URL` 指向 Postgres 时，`harness.init_checkpointer()` 在应用启动阶段切换到 `AsyncPostgresSaver` 并执行 `setup()` 建表，关停时释放连接；SQLite 仍使用进程内 `InMemorySaver`。
- 审批中断状态随之持久化，跨进程/重启后可恢复（前提是使用同一 `thread_id` 且数据库可用）。
- Windows 开发环境的默认 Proactor 事件循环无法运行 psycopg 异步连接，`db.py` 在导入时切换为 Selector 事件循环；Linux 生产不受影响。
- 修复：SSE 过滤历史工具输出原来依赖同步 `get_state`，Postgres saver 不支持；改为 `aget_state` 后两个后端行为一致。
- 验证：一次性 `postgres:16` 容器 + 独立测试库，全量测试 `11 passed`；SQLite 同样 `11 passed`；容器已删除。测试改用 `tests/conftest.py` 统一 client fixture，并按测试清空业务表，保证双后端隔离。
- 重启恢复专项验证：`scripts/verify_restart_recovery.py` 分两个独立进程执行——阶段 1 触发危险命令进入待审批后退出，阶段 2 用全新进程从 Postgres 恢复线程状态、批准并完成沙箱命令。实测两阶段均通过（`AsyncPostgresSaver` + 独立进程）。运行方式：

  ```bash
  docker run -d --name harness-pg-smoke -e POSTGRES_USER=harness -e POSTGRES_PASSWORD=harness \
    -e POSTGRES_DB=harness -p 55432:5432 postgres:16
  DATABASE_URL="postgresql+psycopg://harness:harness@127.0.0.1:55432/harness" \
    .venv/Scripts/python scripts/verify_restart_recovery.py phase1
  DATABASE_URL="postgresql+psycopg://harness:harness@127.0.0.1:55432/harness" \
    .venv/Scripts/python scripts/verify_restart_recovery.py phase2
  docker rm -f harness-pg-smoke
  ```

## 13. M1-5 Postgres RLS

- 业务表（sessions、audit_events、approvals、members、skill_packages、skill_files、mcp_connectors、mcp_grants）启用 `ENABLE/FORCE ROW LEVEL SECURITY`；`skill_files` 通过子查询关联 `skill_packages.tenant_id`。
- 每个事务开始时由 SQLAlchemy `after_begin` 事件执行 `SELECT set_config('app.tenant_id', ..., true)` 并 `SET LOCAL role = 'harness_app'`（NOSUPERUSER、NOBYPASSRLS）。第二步是关键：Docker 的引导用户是超级用户，会静默绕过 RLS，降权后遗漏租户过滤的查询会被直接拒绝。
- 应用代码统一走 `tenant_db(principal)`，会话把 `tenant_id` 写入 `session.info`；`StreamingResponse` 任务中丢失的 contextvar 不再影响隔离。
- 旁路：策略保留 `app.bypass_rls = 'on'` 例外，目前仅测试清理可用；清理脚本以超级用户身份运行本身就不受 RLS 限制。
- 验证：`tests/test_m1_rls.py` 用 `tenant_admin` 身份跨租户查询（带与不带条件）都返回空；Postgres 全量 `12 passed`，SQLite `11 passed` + 1 skipped；重启恢复脚本在 RLS 生效下复跑通过。

## 14. M1-6 OIDC 登录

- `AUTH_MODE=dev|oidc`：`dev` 保留开发态登录（本地/测试默认）；`oidc` 下 `/api/auth/dev-login` 直接 403。
- 流程：`GET /api/auth/oidc/login`（302 到 IdP，PKCE S256 + state + nonce）→ IdP 回调 `/api/auth/oidc/callback`（换令牌、RS256 JWKS 验签、iss/aud/exp/nonce 校验）→ 生成 60 秒一次性登录码 302 回前端 → `POST /api/auth/oidc/complete` 换取会话令牌。
- 映射：`oidc_tenant_id`（私有化单租户）固定租户；`oidc_user_claim`（默认 `preferred_username`）取用户；`oidc_role_mapping` JSON 把 IdP 组映射为 harness 角色，按 `member < auditor < project_admin < tenant_admin` 取最高。
- 未注册用户默认 403 并写审计 `auth.login.rejected`；成员仍由管理员在 `members` 表维护。SCIM 自动开通是后续阶段。
- 安全细节：仅接受 RS256；签名/iss/aud/exp/nonce 任一失败返回 400 且记 `auth.login.failed`；state 与登录码均为 Fernet 加密负载（`AUTH_SECRET` 派生密钥），60 秒过期。
- 测试：`tests/test_m1_oidc.py` 用自签 RSA 密钥对构造假 IdP，覆盖完整闭环、组映射到 `tenant_admin`、未开通 403、换钥篡改 400、过期 400、oidc 模式下 dev-login 403、`/api/auth/config`。

## 15. MCP 互操作实测（datawhalechina 之外的真实服务器）

以用户自建的带 OAuth 的 MCP 服务器（FastMCP 4.0.3 + OAuthProxy，Streamable HTTP，`reference/mymcp`）为对象做了互操作实测，并借此补齐了连接器的两个能力：

1. **路径感知的资源元数据发现**：优先请求 `/.well-known/oauth-protected-resource/<url路径>`（FastMCP 4.x 带 `/mcp` 后缀），再回退到 origin 级元数据，再取 RFC 8414 / OIDC 发现；`/mcp` 的 401 会返回 `WWW-Authenticate: Bearer resource_metadata=...`（与规范一致）。
2. **RFC 7591 动态客户端注册（DCR）**：`MCPAdapter`/FastMCP 生态的服务器普遍要求 DCR；`register_client()` 向 `registration_endpoint` 注册 `redirect_uris`/PKCE 公共客户端，返回的 `client_id` 持久化到 `mcp_connectors.client_id_registered`，授权 URL 与换令牌优先使用该 ID，未提供 DCR 的服务器回退到固定 `MCP_OAUTH_CLIENT_ID`。

实测结果（服务器以假 Gitee 凭证本地运行，端口 8100）：路径感知发现命中、`/register` 成功返回 `client_id`（UUID）、授权 URL 正确携带该 `client_id`、`redirect_uri` 指向我们的回调、401 挑战头符合规范。

**端到端实测（用户提供的真实 Gitee OAuth 凭证）已通过**，完整链路：

```
harness(:8001) 发起授权 → 用户 MCP 服务器(:8000) DCR → Gitee 登录授权
→ OAuthProxy 回调 → harness 换令牌并加密落库
→ connector_tools 加载 7 个带前缀工具（mymcp_get_time 等）
→ Agent 调用 get_time 返回 "[yanyifei_wz] 服务器当前时间..."
→ 高危工具 save_note 触发 interrupt → 批准 → "[yanyifei_wz] 已保存（共 1 条）"
```

过程中发现并处理的三个真实互操作问题：

1. **服务器未配置 `valid_scopes` 时任何 scope 都会被 DCR/授权拒绝**（`invalid_scope`）：连接器改为——连接器未配置 scope 时，注册与授权均不带 scope 参数。
2. **OAuthProxy 同意页的浏览器绑定 Cookie 在 HTTP 环境 + 部分浏览器下会丢失**，导致 Gitee 回调时报 "Authorization session mismatch"：在本地测试副本 `reference/mymcp/server_gitee.py` 给 `OAuthProxy` 加了 `require_authorization_consent=False`（仅测试用途，原仓库未改；生产应部署 HTTPS 后保留绑定校验）。
3. **授权错误分支**：OAuthProxy 出错时回跳带 `error/error_description` 而非 `code`，回调端点已增加错误分支，直接透出具体原因而不是笼统的 422。

测试凭证已写入 `reference/mymcp/.env`（目录不入 git）；由于凭证出现在过聊天记录中，建议用户在 Gitee 后台重置该应用的 Client Secret。两个测试进程已停止。

**CI 固化（M2-5）**：`tests/test_m2_mcp_interop.py` 把上述链路做成可重复的自动化测试——进程内启动 reference/mymcp 服务器（patch `httpx.get` 使 Gitee 验证器接受任意 token，patch 必须覆盖 mint 与工具调用全程，此前作用域过早退出是主要坑），用 OAuthProxy 自身的 DCR + 授权码兑换铸造真实 FastMCP token（`register_client` → 写 `ClientCode` → `exchange_authorization_code`），seed 进 harness 的 `mcp_grants` 后走 `connector_tools` 全链路断言：7 个工具按 allowlist 过滤（get_time/roll_dice 保留、list_my_repos 被过滤）、前缀正确、`get_time` 真实调用返回 `[ci-user]`。所有协程跑在服务器线程的事件循环上（存储状态绑定该 loop）。依赖 `reference/mymcp` checkout，缺失时自动跳过；无需真实 Gitee 凭证，CI 可跑。

## 20. M2-6 审批详情、部署收尾与 CI

- 审批面板：待审批卡片展示完整上下文——kind 徽章 + 会话短 ID + 命令以等宽块呈现 + 工具审批逐个 action 显示工具名与 JSON 参数；批准/拒绝按钮不变。前端构建通过。
- docker-compose：新增 `web` 服务（node:22-alpine，Next dev 挂载 `./web`，`API_BASE_URL` 指向 api）；api 增加 `AUTH_MODE`/`MCP_ALLOW_LOCAL` 环境变量；Docker 沙箱模式下挂载 `docker.sock`（文档标注安全边界：等于宿主 root 等价权限，仅限可信环境）。
- CI：`.github/workflows/ci.yml`——后端 job（uv sync --extra docker、ruff、pytest，SQLite + mock 沙箱）与前端 job（npm ci + build）。

## 21. M2-7 逐字流式输出

- 后端 `service.run`：`agent.ainvoke` 改为 `agent.astream(stream_mode=["messages", "values"])`——`messages` 通道产出 `AIMessageChunk` 增量（deepagents/LangGraph 原生支持按 token 输出），`values` 通道拿最终 state；增量收集进 `RunResult.deltas`，最终文本/工具输出/审批逻辑不变。
- SSE 协议新增 `message.delta` 事件（`{"text": piece}`），在 `run.started` 与 `tool.executed`/`run.completed` 之间按到达顺序发出；真模型下即逐字输出。
- 前端 `workbench.tsx`：首个 delta 创建流式 assistant 气泡（署名"Agent（输出中…）"），后续 delta 追加；`run.completed` 用完整文本校准（处理流被打断的场景）；打字指示器只在尚无 delta 时显示。
- 验证：SSE 事件序列断言 `run.started → message.delta×N → run.completed`（5 个 delta 的脚本模型）；全量 29 passed + 5 skipped，ruff 全过，前端构建通过。
- 边界：delta 是到达顺序整段推送（非 token 级逐字动画）；工具调用期间无 delta（LLM 未产出），恢复后继续。


## 16. M2-1 Docker 沙箱后端

关于"E2B 能否 Docker 部署"的结论：官方自托管（e2b-dev/infra）是整套 Kubernetes 基础设施，不能单容器跑；云端版需要 API Key。对单主机部署，同样的隔离语义可以直接用 Docker 实现——为此新增 `DockerSandboxBackend`（`SANDBOX_MODE=docker`）：

- 每个后端实例起一个一次性容器（默认 `python:3.13-slim`，`network_disabled=True`，`/workspace` 工作目录），`weakref.finalize` 在实例回收/进程退出时强制删除容器，实测无残留。
- `execute` 经 `exec_run` 在容器内执行，区分 stdout/stderr，非零退出码如实上报。
- `upload_files`/`download_files` 用 tar 流（`put_archive`/`get_archive`）实现，支持子目录路径。
- 实例间文件系统完全隔离（实测两个 sandbox 互不可见）；镜像缺失时自动 pull。
- 配置：`SANDBOX_MODE=docker` + `DOCKER_SANDBOX_IMAGE`（默认 `python:3.13-slim`）；需要 `uv sync --extra docker`。E2B 适配器保留，将来有 k8s/云端 Key 时切换 `SANDBOX_MODE=e2b` 即可。
- 测试：`tests/test_m2_docker_sandbox.py` 4 个集成测试（执行、非零退出码、上传下载回环、实例隔离），Docker daemon 不可用时自动跳过。全量 21 passed + 1 skipped，ruff 全过。
- 边界：单机方案，无多节点调度与快照恢复；容器网络默认关闭（MCP 等需要联网的能力走 harness 进程侧的连接器，不经过沙箱）。

## 17. M2-2 会话历史持久化

- 新增 `messages` 表（tenant_id/session_id/role/content/payload/created_at，纳入 RLS）；每次运行的完整轨迹落库：用户 prompt → 工具输出（逐条）→ 审批请求/审批决定（system 消息，payload 带 approval_id）→ 最终回复（assistant）。
- 回放 API：`GET /api/sessions/{id}/messages`，按租户 + 会话过滤（跨租户 404）；前端切换会话时自动拉取渲染，刷新/重启后对话现场恢复。
- 前端 `workbench.tsx` 在 `sessionId` 变化时拉取历史；新运行期间仍走 SSE 实时追加。
- 测试：`test_messages_persist_and_replay` 验证落库顺序（user → tool → assistant）、内容匹配、跨租户 404。全量 18 passed + 5 skipped，ruff 全过，前端构建通过。
- 边界：运行中的 SSE 流与回放之间不做增量同步（切回会话即重新拉取）；消息表与 checkpointer 独立，checkpointer 服务于运行恢复，messages 服务于用户回放。

## 18. M2-3 Skill 规范校验与沙箱脚本挂载（依据课程 ch07）

对照 `reference/deepagents-in-action/content/ch07-skills.md`（Agent Skills 规范与企业实践）补齐的两个缺口：

1. **SKILL.md 规范校验**（`skill_spec.py`）：创建与发布时校验 frontmatter——`name` 必填、小写+数字+单连字符、≤64 字符且必须与包名一致（规范要求与父目录名一致）；`description` 必填 ≤1024 字符（它是 Agent 匹配 Skill 的主要依据，ch07 强调质量决定召回）；`compatibility` ≤500 字符、`metadata` 须为映射；正文非空，超过 ~5k token / 500 行时拒绝并提示拆分到 `references/`（ch07 的正文预算建议）。违规返回 400 并逐条列出错误。
2. **沙箱脚本挂载**（`sync_skills.py`）：ch07 指出 Skill 引用的脚本只有到达沙箱才能执行，需要"运行前上传"的同步层。新增 `SkillSandboxSync` 中间件——`before_agent` 时把该租户全部已发布 Skill 文件（经 RLS 校验的 `published_packages`）以 `skills/<name>/<path>` 上传进沙箱 `/workspace/`，Agent 可按 SKILL.md 指令直接 `python /workspace/skills/<name>/scripts/run.py` 执行；同步失败只告警不阻断运行。系统提示词已说明该镜像路径。
- 测试：`tests/test_m2_skill_spec.py` 覆盖规范校验的正反用例、创建/发布拒绝违规 SKILL.md、端到端脚本上传（RecordingSandbox 断言 `skills/demo-skill/SKILL.md` 与 `scripts/hello.py` 到达沙箱）。全量 24 passed + 5 skipped，ruff 全过。
- ch07 的其余建议已天然满足或暂不适用：租户只读隔离我们用 `DbSkillBackend`（只读 + RLS）实现，强于 deny 规则；多源 last-wins 覆盖暂无第二 Skill 源；QuickJS 解释器属另一条执行路径，未引入。

## 19. M2-4 共享 + 个人 Skill 分层（ch07 模式）

- 数据：`skill_packages` 加 `owner_user_id`（NULL = 共享层），唯一约束改为 `(tenant_id, owner_user_id, name)`——共享层与各用户的个人层各自重名不冲突；`visibility` 取值 `shared | personal`。
- 后端路由：`CompositeBackend` 挂 `/skills/shared/`（`DbSkillBackend`，只读、仅 published）与 `/skills/personal/`（`PersonalSkillBackend`，按用户过滤；**Agent 可写**——write/edit/delete 落库为该用户的包，draft 状态对自己可见，发布后进入发现列表）。`SkillsMiddleware(sources=[shared, personal])` 顺序即优先级，同名时个人覆盖共享（last-wins）。
- 权限：共享层创建/发布仅管理员；个人层任何 member 可创建、仅所有者可发布/撤回；Agent 写入自动归属当前用户。跨用户读写被 owner 过滤阻断（实测 bob 读 alice 的个人包为 `file_not_found`）。
- API：新增 `GET /api/skills`（当前用户可见的两层列表）；`POST /api/admin/skills` 的 `visibility` 支持 `personal`（member 可用）。
- 沙箱同步：`SkillSandboxSync` 镜像两层文件到 `/workspace/skills/shared/...` 与 `/workspace/skills/personal/...`。
- 前端：新增"我的 Skills"页（所有角色可见）——分共享库/我的 Skills 两区展示，个人层可新建（SKILL.md 编辑器）、发布/撤回；管理员仍走管理后台管理共享层。
- 修复：SSE 流式生成器在请求上下文之外执行，contextvar 中的 principal 丢失，导致个人层所有权解析失败——生成器入口重新 `set_principal`。
- 测试：`tests/test_m2_skill_layers.py` 覆盖个人层读写、跨用户隔离、Agent 经 write_file 创建个人 Skill、同名 last-wins 生效。全量 28 passed + 5 skipped，ruff 全过，前端构建通过。



