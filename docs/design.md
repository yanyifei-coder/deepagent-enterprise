# 企业级 Agent Harness 设计

> 状态：架构与选型已确认；M0 后端骨架已实现，M1/M2 为计划。最后更新：2026-12-06。
> 本文描述目标架构。当前代码的实际范围、已知边界与验证结果见 [M0 实现说明](m0-implementation.md)。

## 1. 目标与定位

基于 Python 版 deepagents 构建企业级 agent harness，对标 Codex 与 WorkBuddy Enterprise 的企业能力：多租户、策略管控、服务端沙箱执行、审计、管理后台、Skills 治理、MCP OAuth。

产品差异点：模型无关、可完全私有化、可定制中间件与行业 Skill，且客户端只通过浏览器访问。

### 竞品企业级基线

| 能力 | Codex | WorkBuddy Enterprise |
| --- | --- | --- |
| 形态 | 本地 App/CLI/IDE + Codex cloud | CodeBuddy、WorkBuddy、Managed Agents |
| 部署 | SaaS 为主，支持 Bedrock | SaaS / 专享 VPC / 私有化（信创） |
| 执行隔离 | OS 级沙箱 + 云端沙箱 | 每 Agent 独立沙箱、Checkpoint、COW fork |
| 策略管控 | 管理员强制 requirements、Starlark 命令规则、网络代理白名单 | 安全中心、高危操作二次确认、工作区信任 |
| 身份与权限 | SSO/SCIM/RBAC、自定义角色 | OneID 统一登录、组织权限 |
| 审计 | OpenTelemetry 事件导出、Compliance API | 调用链 Trace、安全审计日志 |
| 管理后台 | 管理员控制台 | 运行观测、评测、AI 资产、Credits 用量、组织权限 |
| 长任务 | Codex cloud 异步任务 | 7×24 长周期异步 Session、自动休眠唤醒 |

共性是“大脑（Harness）”与“身体（Runtime）”分离，管控面统一、运行面按租户隔离。

## 2. 已确认的决策

| 项 | 决定 |
| --- | --- |
| 语言栈 | Python |
| 依赖管理 | `uv` 建虚拟环境 + `uv.lock` 锁版本 |
| Agent 内核 | deepagents 用最新版（2026-12-06 解析为 0.7.44），业务代码外层套自己的接口 |
| 沙箱 | 暂定 E2B；自托管走 E2B Embed；规模化备选 Kubernetes Agent Sandbox + gVisor/Kata |
| GPU | 无需求，E2B 仅 CPU 不构成冲突 |
| 访问方式 | 纯 Web 端，客户端不执行任何代码 |
| 执行位置 | 脚本只在服务端沙箱运行，Harness 本地不执行 |
| Skills | 存数据库、按租户隔离；M1-1 已实现数据库后端与管理 API |
| 管理后台 | 必做，M1 |
| MCP OAuth | 平台只作为客户端连接外部 MCP 服务器；授权按用户委托；M1 |
| 前端 | Next.js App Router + shadcn/ui（基于 Tailwind），用户工作台和管理后台共用；M1-3 已完成 |

deepagents 仍是 0.x，存在破坏性变更风险。依赖版本由 `uv.lock` 固定，但业务代码必须依赖本项目自己的接口，而非直接依赖 deepagents 的类型。

## 3. 总体架构

```
┌────────── 管控面（共享，无租户代码执行）──────────┐
│ 浏览器工作台 │ 管理后台（租户/成员/策略/模型/用量/审计）│
│ API 网关：OIDC 认证 → tenant_id 注入                │
│ Harness 服务：deepagents + 租户上下文 + 策略/审计中间件│
│   ├ 任务队列（长任务 7×24）  ├ Checkpointer(PG)     │
│   ├ MCP 连接器与 OAuth 令牌   └ Skills 数据库后端     │
│   └ 审计/OTel → SIEM        └ KMS / 模型网关 / 配额 │
└───────────────┬───────────────────────────────────┘
                │ BackendProtocol 调用（带租户上下文）
┌────────── 运行面（按租户/会话隔离）────────────────┐
│ 沙箱编排器：预热池 → 分配 → 快照 → 暂停/恢复 → 回收  │
│ 沙箱：E2B Firecracker microVM（或 K8s + gVisor/Kata）│
│   ├ 内置执行接口：ls/read/write/edit/glob/grep/execute│
│   ├ 出网白名单代理 + 短时凭证                       │
│   └ 大租户：独立节点池；私有化：整套 Helm 部署       │
└───────────────────────────────────────────────────┘
```

关键原则：

- 管控面不执行租户代码，只处理编排、鉴权、策略、审计。
- 任何文件操作与命令执行都经 `BackendProtocol` 转发到沙箱；禁止 `LocalShellBackend` 和指向宿主目录的 `FilesystemBackend`。
- 浏览器只接收 SSE 事件、产物和审批界面，不运行脚本。

## 4. 多租户

- 层级：Organization（租户）→ Project → Workspace/Session。所有表带 `tenant_id`。
- 身份：`tenant_id` 只从服务端认证结果取，写入请求上下文；绝不信任请求体或模型输出。
- 隔离：应用层按租户过滤 + Postgres RLS 第二道防线（M1-5 已实现：业务表 FORCE RLS，事务开始注入 `app.tenant_id` 并以非超管角色 `harness_app` 执行，遗漏租户过滤的查询会被拒绝）；LangGraph checkpointer 与 Store 的 namespace 包含 `tenant_id/user_id/thread_id`。
- 模型与成本：每租户模型路由、密钥存 KMS、独立限流与 Credits 配额、可选数据驻留。
- 运行时隔离三档：共享集群每会话独占沙箱 → 大租户专属节点池 → 整套私有化部署。
- 成员离职或移除时，撤销其名下全部 MCP 授权。

## 5. 服务端执行与沙箱

- 实现自定义沙箱后端（继承 `BaseSandbox`），只需实现 `execute()`、`upload_files()`、`download_files()` 和 `id`；文件工具由基类派生。
- E2B Embed：Linux + KVM 单机 `docker compose up`，Firecracker microVM、暂停恢复、fork、按沙箱出口防火墙与域名黑白名单；官方定位为评估用途，规模化需评估多节点或企业 BYOC。
- 生命周期：预热池 → 会话分配 → 快照/暂停 → 恢复 → TTL 回收。
- 命令策略：危险命令在工具调用层拦截并触发审批；命中禁止规则的命令直接拒绝；审批使用 LangGraph `interrupt()` + checkpointer 持久化。
- 出口与凭证：每租户 network policy 与出网白名单代理；沙箱内不放长期密钥，需鉴权的工具在 Harness 侧调用或由代理注入凭证。

## 6. Skills

- 存储：`skill_packages`（名称、版本、可见范围、状态、内容哈希）、`skill_files`（相对路径与内容/对象存储引用）、`skill_grants`（角色或项目授权）。
- 加载：用 `CompositeBackend` 把 `/skills/` 路由到数据库后端；命名空间由服务端租户上下文决定。多源顺序 `/skills/platform/`、`/skills/tenant/`、`/skills/project/`，同名后者覆盖前者。
- 脚本与资源：会话创建时按授权列表物化到沙箱只读目录；Skills 中间件只负责把元数据注入提示词，脚本执行依赖沙箱。
- 版本治理：上架前静态扫描与人工审核，Agent 运行时对 Skill 目录只读；每个会话记录实际使用的 Skill 版本以便审计复现。
- 注意：Skills 每个 thread 只加载一次，更新对新会话生效；热更新需重置 `skills_metadata`。自定义子 Agent 不继承主 Agent 的 Skills。

## 7. MCP OAuth

- 范围：平台仅作为 MCP 客户端连接外部服务器，不作为 MCP 服务器对外提供工具。
- 技术基线：`langchain[mcp]>=1.4.0` 的 `MCPAdapter`（beta，需套自己的接口），支持 Bearer Token、完整 OAuth 2.1、动态客户端注册、CIMD、按用户鉴权。
- 连接器注册表：`tenant_id`、地址、鉴权方式、作用域、工具白名单、风险等级；租户管理员登记，成员才能使用。
- 授权流程：工具调用收到 401 后由协议栈完成发现与注册；浏览器同意页通过运行中断弹出，回调落库后恢复运行，与命令审批共用中断机制。
- 令牌：按“租户 + 用户 + 连接器”加密存储，支持刷新；管理员可撤销但看不到明文；令牌不进入沙箱和提示词。
- 传输约束：租户注册的 MCP 服务器只允许远程 streamable HTTP。stdio 不走 OAuth，且会在 Harness 主机拉起子进程，与“Harness 本地不执行代码”冲突。
- 危险工具：利用 `destructiveHint` 元数据置于人工审批之后；MCP 返回内容按不可信输入处理。
- 工具命名：工具名必须形如 `<connector>_<tool>`，否则多服务器同名工具无法区分；审批配置 `interrupt_on` 使用带前缀的最终工具名。课程里的 `MultiServerMCPClient(tool_name_prefix=True)` 在新版 `MCPAdapter` 中没有等价参数，本项目在 `mcp.py` 适配层用 `tool.model_copy(update={"name": ...})` 实现（已验证可正常调用）；新版如需 interceptor，应改用 `fastmcp.Client` 的扩展点或退回旧适配器。
- 凭证注入：凭证由应用配置或客户端 interceptor 注入，绝不作为模型可填写的工具参数；远程 HTTP 必须 TLS，并限制可连接主机，阻断 localhost 与云元数据地址（SSRF）。
- 已核实：`langchain[mcp]` 的 `MCPAdapter` 通过 `fastmcp.Client(url, auth=...)` 支持 Bearer Token 字符串和 `"oauth"`；本项目走自己的 OAuth 授权码流程，把访问令牌作为 Bearer 传给客户端，不把客户端交互留在服务端。
- 实现状态（M1-2）：租户管理员注册连接器；成员发起 OAuth（PKCE + S256 + `resource` 参数）、回调换令牌；令牌按“租户 + 用户 + 连接器”用 Fernet 加密存储（密钥由 `AUTH_SECRET` 派生，生产应换 KMS）；只加载远程 HTTP 服务器，禁止 localhost/stdio；工具前缀与高危工具审批已接入 Agent。

## 8. 管理后台

| 模块 | 管理内容 |
| --- | --- |
| 租户与成员 | 租户、团队、角色（平台管理员、租户管理员、项目管理员、成员、审计员）、SSO、SCIM |
| MCP 连接器 | 注册、鉴权配置、作用域、工具白名单、连通性测试 |
| 授权与凭证 | 各成员授权状态与撤销 |
| Skills | 市场、审核发布、版本、按项目或角色授权 |
| 策略 | 命令规则、审批门槛、出口白名单、沙箱并发与配额 |
| 模型与成本 | 模型路由、租户配额、用量看板 |
| 会话与观测 | 运行总览、工具调用 Trace、回放 |
| 审批工作台 | 危险命令、高危 MCP 工具、OAuth 授权 |
| 审计与合规 | 不可篡改日志、保留策略、导出 SIEM |

后台与业务共用后端服务，走独立管理 API 路由；权限在服务端校验，后台操作本身也写审计日志。前端用 Next.js App Router + shadcn/ui：新版 shadcn 基于 Base UI，`DialogTrigger` 用 `render` 而非 `asChild`；数据表格用 shadcn Table。

## 9. 安全模型

- 沙箱不能防提示词注入；命令策略、出口白名单、审批与审计共同构成边界。
- 沙箱内不放密钥，阻断云元数据地址（`169.254.169.254` 等），默认拒绝出网并显式放行过滤型 DNS。
- 工具结果与 Skill 内容按不可信输入处理；不因为“来自 Skill”而放宽策略。
- 审计记录 `tenant_id/user_id/session_id`、命令、审批决策与工具结果摘要，写入后不可改写。
- 私有化客户需要镜像预置与离线部署方案，E2B Embed 所需镜像需提前确认可拉取。

## 10. 路线图

| 阶段 | 内容 |
| --- | --- |
| M0（已完成） | 租户上下文、会话 API、服务端沙箱执行、命令策略、审批中断、审计落库、SSE、mock 沙箱与 E2B 适配层 |
| M1-1（已完成） | 管理后台基础 API（成员/角色、Skills 登记与发布审核）、Skills 数据库只读后端与 Agent 接入 |
| M1-2（已完成） | MCP 连接器注册表、按用户 OAuth 委托、令牌加密存储、工具名前缀与高危工具审批 |
| M1-3（已完成） | Next.js + shadcn/ui 工作台：登录、会话、SSE 对话、审批面板、连接器/Skills/成员/审计管理页 |
| M1-4（已完成） | 持久 checkpointer：DATABASE_URL 指向 Postgres 时自动切换 AsyncPostgresSaver，SQLite 保持内存回退；已在真实 Postgres 上跑通全量测试 |
| M1-5（已完成） | Postgres RLS：业务表 FORCE 行级安全，事务开始注入 `app.tenant_id` 并降权到 `harness_app` 角色，越权查询有专项断言 |
| M1-6（已完成） | OIDC 登录（授权码 + PKCE + JWKS 验签）：AUTH_MODE 开关、claims 映射角色、未注册用户拒绝、一次性登录码换会话令牌；假 IdP 测试覆盖 |
| M1（剩余） | SCIM 用户同步、SaaS 每租户 IdP 配置 |
| M2 | 预热池与快照恢复、异步长任务、Event Streaming v3、`FilesystemPermission` 声明式权限、Todo 规划、评测体系与成本看板 |
| M3 | 私有化 Helm、KMS/BYOK、SIEM 导出、专属节点池 |

## 11. 待决项

1. 先做 SaaS 多租户，还是先做单租户私有化（不影响 M0）。
2. 是否有可用的 Linux + KVM 主机运行 E2B Embed；暂无则继续用 mock 沙箱。
3. 企业身份源（OIDC/SAML 供应商）与 SCIM 对接范围。
4. E2B 单机版在目标并发下的实测数据（冷启动、并发创建、暂停恢复）。

## 12. 参考课程与采纳清单

用户提供的中文课程：[datawhalechina/deepagents-in-action](https://github.com/datawhalechina/deepagents-in-action)（《Deep Agents 实战》，17 章）。文字内容采用 CC BY-NC-SA 4.0，本项目只记录链接和结论，不复制原文。

本地已浅克隆到 `reference/deepagents-in-action/`（`git clone --depth 1`，当前为 `48842e2 chore: optimize assets`），该目录已加入 `.gitignore`。章节正文在 `content/`，需要查证时直接搜索该目录，不依赖在线站点。

| 课程章节 | 对本项目的价值 | 采纳计划 |
| --- | --- | --- |
| 第 3 章 虚拟文件系统 | Backend 与上下文工程语义 | 已通过 `DbSkillBackend` + `CompositeBackend` 实践 |
| 第 7 章 Skills | 渐进式披露、技能匹配 | 已实现数据库发布/可见性控制；脚本物化待 M1 |
| 第 9 章 HITL | `interrupt_on`、审批恢复协议、`when` 条件中断 | M1 MCP 工具审批按带前缀工具名配置；现有命令审批继续用 `interrupt()` |
| 第 10 章 沙箱 | 沙箱隔离与安全运行代码 | E2B 接入时按此章做冒烟测试 |
| 第 11 章 文件系统权限 | `FilesystemPermission` 声明式规则、first-match-wins、默认允许 | M2 加 `/skills/**` 只读基线；注意它不覆盖 `execute` 与 MCP 工具 |
| 第 12 章 MCP | 工具前缀、名称冲突、stdio 风险、凭证注入 | M1 直接采纳，见第 7 节 |
| 第 13 章 评分量规 | `RubricMiddleware` 验收闭环 | M2 评测体系 |
| 第 14 章 Streaming | Event Streaming v3 typed projections、前端事件适配 | M2 替换当前步骤级 SSE，支持 token/子 Agent/工具事件 |
| 第 16 章 动态子 Agent | 代码编排多 Agent | M2 长任务编排 |
| 第 17 章 决策模型 | 模型路由与 Auto Mode | 管理后台模型路由 |
| v0.7 迁移章 | 默认提示词变轻、Todo 不再默认、中间件原位覆盖 | 升级依赖时用评测与 Trace 回归；需要规划时显式启用 `TodoListMiddleware` |

重要边界（课程明确强调）：`FilesystemPermission` 只覆盖内置文件工具，不覆盖自定义工具、MCP 工具和沙箱 `execute`；规则无匹配时默认允许，白名单必须以全局拒绝结尾。

## 13. 参考资料（2026-12-06 核实）

- [deepagents sandboxes](https://docs.langchain.com/oss/python/deepagents/sandboxes)
- [LangChain sandbox integrations](https://docs.langchain.com/oss/python/integrations/sandboxes)
- [Deep Agents Skills](https://docs.langchain.com/oss/python/deepagents/skills)
- [Deep Agents 实战课程（datawhalechina）](https://github.com/datawhalechina/deepagents-in-action)
- [MCP in LangChain: stateless protocol, elicitation](https://langchain.com/blog/mcp-in-langchain-stateless-protocol-elicitation-and-more)
- [MCP Authorization spec (2025-06-18)](https://modelcontextprotocol.io/specification/2025-06-18/basic/authorization)
- [E2B Runtime / Embed](https://github.com/e2b-dev/runtime)
- [Running Codex safely](https://openai.com/zh-Hant-HK/index/running-codex-safely/)
- [WorkBuddy 权限与安全沙箱](https://www.codebuddy.cn/docs/workbuddy/From-Beginner-to-Expert-Guide/Function-Description/Permission-Modes)
- [CodeBuddy 企业版](http://www.codebuddy.cn/docs/ide/Codebuddy-enterprise-edition/Codebuddy-enterprise-edition-Overview)
