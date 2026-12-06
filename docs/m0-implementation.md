# M0 实现说明

> 本文只描述当前仓库里已经实现的内容。目标架构见 [设计文档](design.md)。

## 1. 环境与版本

- Python 3.13（由 `uv` 创建，项目要求 `>=3.12`）。
- `uv.lock` 锁定的关键版本：deepagents 0.7.44、langchain 1.5.2、langgraph 1.2.25、fastapi 0.165.2、sqlalchemy 2.1.10。
- 默认 `SANDBOX_MODE=mock`；E2B 为可选依赖（`uv sync --extra e2b`）。
- 默认数据库 `sqlite+aiosqlite:///./data/harness.db`；`docker-compose.yml` 提供 Postgres。

## 2. 文件职责

| 路径 | 职责 |
| --- | --- |
| `src/agent_harness/app.py` | FastAPI 路由、SSE 事件、管理员角色校验 |
| `src/agent_harness/service.py` | 运行 Agent、处理中断、恢复审批、写审计 |
| `src/agent_harness/harness.py` | deepagents Agent 工厂、模型与 checkpointer 装配 |
| `src/agent_harness/middleware.py` | 工具调用层的策略拦截与审批中断 |
| `src/agent_harness/policies.py` | 需审批/直接拒绝的命令规则 |
| `src/agent_harness/sandbox.py` | mock 沙箱、E2B 适配器、后端工厂 |
| `src/agent_harness/db.py` | SQLAlchemy 模型、审计/会话工具函数 |
| `src/agent_harness/security.py` | 开发态 HMAC 令牌签发与校验 |
| `src/agent_harness/context.py` | 租户上下文 `contextvar` |
| `src/agent_harness/config.py` | 环境变量配置 |
| `tests/test_m0.py` | 端到端测试 |
| `docker-compose.yml` / `Dockerfile` | Postgres + API 容器编排 |
| `README.md` | 快速开始与 M0 边界 |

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

SSE 事件：`run.started`、`tool.executed`、`approval.requested`、`run.completed`、`error`。事件粒度是工具调用与运行状态，不是逐 token 输出。

## 4. 数据模型

| 表 | 主要字段 |
| --- | --- |
| `sessions` | `id`、`tenant_id`、`user_id`、`title`、`created_at` |
| `audit_events` | `id`、`tenant_id`、`user_id`、`session_id`、`event_type`、`payload`(JSON)、`created_at` |
| `approvals` | `id`、`tenant_id`、`user_id`、`session_id`、`command`、`status`、`created_at` |

审计事件类型：`auth.login`、`session.created`、`run.started`、`tool.call`、`approval.requested`、`approval.decided`、`run.completed`。应用只追加，不提供改写接口。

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

2026-12-06 结果：`5 passed`；ruff `All checks passed!`。

测试项：

1. `test_harness_never_starts_local_subprocess` — 沙箱执行与本地无进程。
2. `test_dangerous_command_requires_approval_and_is_audited` — 审批、恢复与审计。
3. `test_tenant_isolation` — 跨租户会话与审批不可见，审计只含本租户。
4. `test_admin_route_requires_role` — 管理接口角色校验。
5. `test_denied_command_is_blocked` — 禁止规则不进入沙箱、不产生审批。

## 7. 已知边界与升级方向

| 边界 | 升级方向 |
| --- | --- |
| `InMemorySaver` 仅进程内有效，重启后审批丢失 | Postgres checkpointer |
| 默认 SQLite、租户隔离只在应用层 | Postgres + RLS |
| 开发态 HMAC 令牌 | OIDC/SAML + SCIM |
| mock 沙箱返回固定输出 | 接 E2B Embed 真沙箱 |
| SSE 是步骤级事件 | 逐 token 流式输出 |
| 无前端页面、无管理后台 | React + shadcn/ui（M1） |
| 无 MCP 连接器与 OAuth、无 Skills 数据库后端 | M1 |
| 会话列表/接口未按项目分层，无配额和成本看板 | M1/M2 |
| `docker compose` 编排未在本机实测 | 部署前跑通并补冒烟测试 |

特别说明：最初口头描述的 M0 曾包含“Skills 数据库后端”，实际代码尚未实现，已明确归入 M1，避免文档与代码不一致。

## 8. 接入 E2B

E2B Embed 需要 Linux x86-64/arm64 主机、KVM 与 `/dev/net/tun`、Docker Engine 27+、Compose 2.24+，建议 12 GiB 内存与 20 GiB 磁盘。Windows 开发机不能直接跑。

```bash
uv sync --extra e2b
SANDBOX_MODE=e2b E2B_DOMAIN=http://your-linux-host:3000 uv run uvicorn agent_harness.app:app
```

`E2BSandboxBackend` 采用懒加载方式导入 `e2b`，未安装时给出明确错误。该适配器尚未连接真实 E2B 实例验证，接入后需补一组集成测试（创建、执行命令、暂停恢复、并发创建、回收）。
