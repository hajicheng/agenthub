# CLAUDE.md — AgentHub 项目 AI 协作主文档

> 这是 AgentHub 项目的「项目级 AI 协作约定」。任何 AI 协作工具（Claude Code、Cursor、Codex 等）在本项目工作时**必须**先读此文档，再开始任务。
>
> 本文档与 `openspec/`、`specs/` 配套：CLAUDE.md 定**规则**（怎么做、不做什么），`openspec/specs/` 定 OpenSpec 能力契约，`specs/` 保留编号版详细规格。
>
> **新会话快速上手**：想在不通读代码的前提下建立项目全貌（已实现功能 + 代码地图 + 当前进度），先读[项目概览](./docs/OVERVIEW.md) —— 它定**地图**（做了什么 / 代码在哪），本文档定**规则**。

---

## 1. 项目背景

**AgentHub** 是一个多 Agent 协作平台。一句话定位：

> 把多 Agent 协作做成 IM 群聊体验。Agent 是「联系人」，对话是「工作空间」，Orchestrator 是「群里的项目经理」。

### 核心能力

- IM 范式的会话管理（单聊 / 群聊 / 多会话并行）
- 统一适配器层接入 Claude Code、Codex 等 agent 平台 + 自建 Agent
- Orchestrator 自动拆任务、并行调度、聚合结果
- 产物（代码、网页、文档）内联预览与二次编辑
- 每个会话独立 workspace，Agent 可读写文件、跑命令

### 运行形态

本地运行（`pnpm dev` / `pnpm start`），SQLite 文件数据库，不依赖任何托管服务。

---

## 2. 技术栈（已锁定）

| 层 | 选型 | 不选什么 / 为什么 |
|---|---|---|
| 前端框架 | Next.js 16 App Router + React 19 | 不选 Pages Router。Next.js 16 与旧版有较多 breaking change，写代码前查 `node_modules/next/dist/docs/` |
| 语言 | TypeScript（strict 模式） | 不写 `any`，需要时用 `unknown` 再 narrow |
| 样式 | Tailwind CSS + shadcn/ui | 不引入其他 UI 库；shadcn 是「复制组件到本项目」模式 |
| 状态 | Zustand + Immer middleware | 不用 Redux/Recoil/MobX |
| 后端 | FastAPI + Python | 由 Next.js 转发 API 请求 |
| DB | SQLite（Python `sqlite3`） | 不引入 Postgres/MySQL |
| 流式传输 | WebSocket（一条全局事件连接） | REST 继续承载常规操作 |
| AI SDK | Python `anthropic` 和 `openai` | 通过适配器层屏蔽差异 |
| 群聊编排 | FastAPI 后端的 Python LangGraph | AgentRunner 的逐项委派工具使用 StateGraph 管理审批和执行 |
| 包管理 | pnpm | 不用 npm/yarn（lockfile 唯一） |
| Node 版本 | ≥ 20 | 用 `node --experimental-strip-types` 跑 TS 脚本时需要 |

---

## 3. 架构核心原则

### 3.1 五层分层（不要跨层调用）

```
L5 UI 组件
L4 State + Transport（Zustand store + WebSocket 客户端）
L3 Application Services（AgentRunner、ConversationService、EventBus、ToolExecutor）
L2 Agent Platform Adapters（ClaudeCode/Codex/CustomAgent/Mock）
L1 Persistence（SQLite + workspace 文件系统）
```

**铁律**：
- UI **永远不**直接调 LLM SDK，必须经过 L3
- Adapter **永远不**写 DB，它只负责事件流翻译
- 工具执行（ToolExecutor）属 L3，不是 Adapter 的事

### 3.2 七个核心实体（详见 `specs/01-core-entities.md`）

`Agent` / `Conversation` / `Message` / `Artifact` / `Workspace` / `Tool` / `AgentRun`

修改任一实体的字段时，**必须同步更新 spec 文档**。

### 3.3 统一流式事件（详见 `specs/02-stream-events.md`）

整个系统通过一套 `StreamEvent` 类型粘合：
- L2 Adapter 产生事件
- L3 服务层路由 + 持久化
- L4 WebSocket 推到前端
- L5 store reducer 应用

**新增 Adapter 或 UI 组件时，事件协议是契约，不可绕开**。

### 3.4 Message = parts 数组，不是字符串

```typescript
message.parts = [
  { type: 'thinking', content: '...' },
  { type: 'tool_use', ... },
  { type: 'text', content: '...' },
  { type: 'artifact_ref', artifactId: '...' },
]
```

**不要**把多种内容塞进一个 markdown 字符串再用正则解析。

### 3.5 Artifact 独立于 Message

产物有自己的生命周期、版本、二次编辑。**不要**把产物内容内联到 message 里。

### 3.6 Orchestrator 是特殊 Agent，不是独立服务

普通群聊默认由 Orchestrator 直接回复。Spec 27 允许用户显式 `@Agent` 单轮直连。Orchestrator 通过 `AgentRunner` 和主 Agent 专用的 `delegate_task` 工具逐项审批，默认同步，显式 `mode=async` 支持并行。**不要**为它写独立服务路径。

FastAPI 后端由 `backend/app/runner/orchestration_graph.py` 定义委派工作流。同步结果回到主 Agent 工具循环，异步完成后通过 `delegated_tasks` 和队列合并唤醒。主 Agent 可用 send_to_agent 追问子任务或联系同伴，用 list_pending_requests 和 respond_pending_request 查看并代答子任务问题。权限审批仅限用户。主 Agent 用 `task_status`、`task_cancel` 管理委派。内置和本地 MCP 工具 `list_agent_runs`、`read_agent_output`、`wait_agent_run` 提供受控读取与等待，`submit_output` 提交经 Schema 校验的 JSON。详见 Spec 06、07 与 [28-inter-agent-output.md](./specs/28-inter-agent-output.md)。

可在「设置 → 上下文压缩」指定独立模型、触发阈值、摘要上限及失败降级。压缩使用全局密钥。普通聊天按会话增量压缩较早的公开消息，共享带发言者和来源 ID 的摘要并保留最近原文。`search_chat_history` 只检索当前会话，支持按消息 ID 核对前后文。自定义 Agent 在普通聊天中默认内置此工具，委派和工作流隔离。详见 Spec 13、16 与 [32-long-context.md](./specs/32-long-context.md)。

委派可显式指定 `isolation="worktree"`，复用 `backend/app/services/worktree_service.py`。主 Agent 通过 `read_agent_output(view="diff")` 查看改动，通过 `worktree_cleanup` 回收目录并保留分支。详见 Spec 07、08。

Spec 24 的可视化工作流由 `backend/app/workflow/` 调度。Agent 节点复用 `AgentRunner`、审批和工作区机制，原生会话按工作流节点的 scope 隔离。

独立 Bot 身份与长期记忆由 `backend/app/services/bot_files.py`、`bot_migration.py`、`bot_service.py`、`bot_identity.py` 与 `routers/bots.py` 实现。SQLite 持久化 `bots`、`bot_chats`、`bot_group_members`、`bot_memory_grants`、`bot_run_contexts`、`bot_migrations`；可编辑正文 `SOUL.md`（≤ 4000 字符）与 `MEMORY.md`（≤ 32 KiB）存于 `<dataDir>/bots/<botId>/`，经乐观锁与同目录原子替换提交，并受工作区路径隔离保护（禁止绑定为聊天工作区或被工具读取）。运行时按 `bot_identity.py` 统一解析身份、记忆授权与上下文预算；群聊与编排默认不读取私聊记忆，须按入口与成员显式授权。详见 `openspec/changes/add-bot-identity-and-memory/design.md`。

---

## 4. 代码风格

### 4.1 文件 / 目录命名

- 文件名：`kebab-case.ts`（如 `agent-runner.ts`）
- React 组件文件：`PascalCase.tsx`（如 `ChatWindow.tsx`）
- 测试文件：`*.test.ts` 与被测文件同目录
- 不创建 `index.ts` barrel 文件（除非是 shadcn 风格的 `components/ui/`）

### 4.2 命名约定

| 类型 | 风格 | 例 |
|---|---|---|
| 类型 / 接口 | PascalCase | `Conversation`, `StreamEvent` |
| 变量 / 函数 | camelCase | `agentRunner`, `applyEvent` |
| 常量 | UPPER_SNAKE | `MAX_TOKENS`, `WORKSPACE_ROOT` |
| 枚举值（字面量联合） | snake_case 字符串 | `'tool_use'`, `'web_app'` |
| DB 列名 | snake_case | `created_at`, `agent_id` |
| URL 路径 | kebab-case | `/api/conversations/[id]/messages` |

### 4.3 不要做

- ❌ 不写 `// TODO` 不跟进。要么删，要么开 task
- ❌ 不留废代码 / 注释掉的代码块
- ❌ 不为「将来可能用到」加抽象。三处重复才提抽象
- ❌ 不在业务代码里 `console.log`（用专门的 logger，或临时调试用完即删）
- ❌ 不写多段 docstring。每个函数最多 1 行注释，且只解释 **why**
- ❌ 不引入新依赖而不在 PR / commit 中说明理由

### 4.4 必须做

- ✅ 异常要有上下文（不要 `throw new Error('failed')`，写清楚是什么 failed）
- ✅ 跨进程边界的输入（API body、LLM 输出）必须 zod 验证
- ✅ 所有 LLM 调用 **必须**带 AbortSignal（支持中止）
- ✅ 涉及文件系统的工具必须经过 Workspace 沙箱（见 5.3）

---

## 5. 安全与沙箱

### 5.1 LLM 输出永远是不可信输入

- LLM 生成的 HTML/JS 在 iframe 渲染时必须 `sandbox="allow-scripts"`（不给 `allow-same-origin`）
- LLM 生成的 SQL / shell 命令必须经过白名单或参数化

### 5.2 Bash 工具黑名单（双平台）

黑名单按宿主平台分支。POSIX（macOS / Linux）与 Windows 各一套，由 `get_banned_patterns(platform)` 暴露。新增或调整规则必须同步 `specs/11-platform.md`「命令黑名单」节和 `backend/app/services/security.py`。

**POSIX 黑名单**（节选，完整列表见 spec 11）：
- `rm -rf /` / `sudo` / `chmod 777 /` / fork bomb / `curl|bash` / `wget|sh` / `eval` / `exec ...`

**Windows 黑名单**（节选，完整列表见 spec 11）：
- `del /F /Q C:\` / `rd /S /Q C:\` / `Remove-Item -Recurse -Force` / `format C:` / `shutdown` / `reg delete` / `iex(iwr ...)` / `Set-ExecutionPolicy Unrestricted` / `bcdedit` / `diskpart`

命令在执行前需要匹配对应平台的黑名单。任何「快速放过」必须在 PR 中说明理由。

AgentHub 管理的 Bash 在 sandbox 模式下还会在审批和执行前检查 Spec 20 定义的路径逃逸特征。两种模式的 Bash 子进程均通过 `backend/app/services/env_policy.py` 移除宿主凭据环境变量。

### 5.3 Workspace 沙箱

所有 `fs_read` / `fs_write` / `bash` 工具调用：
- 路径必须解析后落在 **effective cwd** 子树内：`workspace.mode === 'local'` 时是 `workspace.boundPath`，否则是 `workspace.rootPath`
- bash 的 cwd 强制为 effective cwd
- 文件操作校验符号链接解析后的真实路径。读取限于常规文件，写入按路径串行并在同目录原子替换；sandbox 配额按覆盖后的净用量检查。
- **sandbox 模式**：workspace 单目录上限 100MB / 1000 文件（超过拒绝写入）
- **local 模式**：不强制配额（用户用 git 等管理自己的真实项目）；创建会话时 `isPathSafe` 已拒过明显敏感目录（`~/.ssh`、`/etc` 等）

文件与命令工具通过 L3 的 `SandboxProvider` 获取 `LocalSandbox`。只读工具 `fs_read` 支持按行读取，`fs_list` 支持最多三层目录，`fs_glob` 和 `fs_grep` 用于工作区内的文件名与内容搜索。契约见 `specs/21-sandbox-abstraction-and-search-tools.md`。

### 5.4 API Key 管理

Key 来源按优先级（详见 `backend/app/services/settings_service.py` 和 `backend/app/runner/agent_runner.py`）：

1. **`agents.api_key`** — per-agent override（最高优先级；agent 库里单独填）
2. **`app_settings.<provider>_api_key`** — 用户在「设置」面板（Sidebar 齿轮）全局自填，存 SQLite `app_settings` 单行表
3. **`process.env.<PROVIDER>_API_KEY`** — `.env.local` 兜底（dev / CI 友好）

Codex adapter 额外约束：运行时 `CODEX_HOME` / `CODEX_SQLITE_HOME` 始终指向 AgentHub dataDir 下的独立目录（不读取用户本机 `~/.codex/config.toml`，避免 CC Switch 等外部配置影响 AgentHub）；默认 `homeMode = 'inherit_user'` 时仅以 shadow 方式复制本机 `~/.codex/auth.json` 复用登录态，若显式配置 `homeMode = 'isolated'` 或填写实例级 `apiKey` 则完全隔离凭据。Codex 的自定义 `apiBaseUrl` 必须是 Codex/Responses 兼容 endpoint；DeepSeek 等 Chat Completions-only provider 走 CustomAgentAdapter。

约束：

- **绝不**在代码中硬编码 key
- **不引入** keychain / safeStorage / 第三方加密存储 —— 本地单用户场景，DB 文件系统权限已经够；引入 keychain 增加跨平台复杂度（详见 spec 11 与 README）
- 桌面版（Electron，详见 Spec 12）也用这套机制；只是 DB 文件位置改为 `app.getPath('userData')`
- 缺失 key 时，由 adapter 在 `buildClient()` / SDK 内抛错（不要在启动时拒绝服务，因为用户可能只用其中某些 provider）

---

## 6. AI 协作规则（核心）

这一节是本文档的灵魂。任何 AI 协作工具在本项目工作时必须遵守。

### 6.1 三种工作模式

| 模式 | 何时进入 | 行为 |
|---|---|---|
| **Spec 驱动** | 接到「实现 X」类需求 | 先读 `openspec/project.md` 与 `openspec/specs/` 找对应 capability，再读 `specs/` 细节。spec 缺失时**先写 OpenSpec 变更/规格**，让人确认后再写代码 |
| **修复驱动** | 接到「修 bug」类需求 | 先定位根因（不是症状）。写修复前在 task / PR 说明根因 |
| **探索驱动** | 接到「研究 / 设计 X」类需求 | 不写实现代码，输出 spec / 设计文档 |

### 6.2 必须停下来问的情形

不要自作主张。遇到以下情形必须停下来问人：

- 需要新增依赖
- 需要修改 spec 里定义的接口 / 数据结构
- 需要删除 / 重命名已经被多处引用的符号
- 需要修改安全约束（黑名单、沙箱规则）
- 看不懂为什么这段代码这么写（先问，不要重构）
- 用户的请求和某个 spec 冲突

### 6.3 不要做的事

- ❌ 修代码顺手做不相关的「优化」 / 「整理」（每个 PR / commit 一个事）
- ❌ 删除看起来「没用」的代码而不验证有没有外部引用
- ❌ 改 `.env.example` 而不通知（影响所有协作者）
- ❌ 引入新的 LLM SDK / 工具 / 框架而不更新本文档
- ❌ 把多个 spec 的修改塞到一个 PR

### 6.4 输出代码时

- **小步**：每次只解决一个 spec / 一个 task。一次 100 行内能解决就别写 500 行
- **可解释**：每段非平凡逻辑能口头讲清楚为什么这么写
- **可测试**：纯函数能单元测，副作用集中在边界
- **遵守现有模式**：别人怎么写消息渲染，你也怎么写。不要"我觉得换一种更好"

### 6.5 完成任务的自检清单

提交前自检：

- [ ] 修改的代码用 `pnpm typecheck` 过
- [ ] 修改的代码用 `pnpm lint` 过
- [ ] 涉及 spec 的修改，spec 文档已同步更新
- [ ] 新增的工具 / 适配器 / 实体在 CLAUDE.md 中能找到对应章节
- [ ] 没有遗留的 `console.log` / `TODO` / 注释代码
- [ ] 涉及流式事件的修改，没破坏现有事件契约
- [ ] 涉及 DB schema 的修改，已运行 `pnpm db:push`

---

## 7. 提交规范

### 7.1 Commit 格式

```
<type>(<scope>): <subject>

<body, 可选>
```

`type` ∈ `feat`, `fix`, `refactor`, `docs`, `chore`, `test`, `spec`
`scope` 用层名或模块名：`adapter`, `orchestrator`, `ui`, `db`, `spec` 等

例：
- `feat(adapter): add ClaudeCodeAdapter event translation`
- `fix(orchestrator): correct DAG topological sort for cyclic plans`
- `spec(message-model): add artifact_ref part type`

### 7.2 一个 commit 一件事

- 不要把 spec 修改和实现代码混在一个 commit
- 不要把多个不相关功能混在一个 commit

---

## 8. Specs 与 Skills 索引

### `openspec/`（项目规格契约）

- `project.md` — 项目上下文、技术栈、OpenSpec 与旧 specs 映射
- `specs/core-domain/spec.md` — 核心实体和边界
- `specs/stream-events/spec.md` — StreamEvent 协议
- `specs/message-parts/spec.md` — MessagePart 结构
- `specs/artifacts/spec.md` — Artifact 生命周期
- `specs/adapters/spec.md` — Adapter 契约与 Claude/Codex/Custom 边界
- `specs/orchestrator/spec.md` — Orchestrator 调度
- `specs/tools/spec.md` — 工具系统与审批
- `specs/persistence/spec.md` — SQLite/Drizzle 持久化
- `specs/frontend/spec.md` — 前端状态与渲染
- `specs/agent-builder/spec.md` — Agent 创建/编辑
- `specs/platform-security/spec.md` — 平台安全与命令黑名单
- `specs/desktop-electron/spec.md` — Electron 桌面版
- `specs/conversation-context/spec.md` — 跨 run 上下文
- `specs/mobile-companion/spec.md` — 移动伴随 App

### `specs/`（编号版详细规格）

- `01-core-entities.md` — 7 个核心实体的字段定义
- `02-stream-events.md` — StreamEvent 完整事件类型
- `03-message-parts.md` — MessagePart 各类型详解
- `04-artifacts.md` — Artifact 类型与渲染契约
- `05-adapter-interface.md` — AgentPlatformAdapter 接口
- `06-orchestrator-flow.md` — Orchestrator 三阶段工作流
- `07-tools.md` — 内置工具清单与签名
- `08-db-schema.md` — Drizzle schema 与索引（含 app_settings 全局 key 表）
- `09-frontend-architecture.md` — 前端状态结构与事件应用
- `10-agent-builder.md` — 自建 Agent 流程
- `11-platform.md` — 平台抽象（POSIX / Windows shell 选择、双平台黑名单、子进程清理）
- `12-desktop-electron.md` — 桌面版（Electron 打包 DMG / EXE，进程模型 / 路径迁移）
- `13-conversation-context.md` — 跨 run 对话历史序列化（MessagePart → OpenAI ChatMessage、pinned 注入、agent 视角）
- `14-mobile-remote.md` — 移动端伴随 App（Capacitor / Tailscale / 远程审批）
- `15-external-mcp.md` — 外部 MCP 工具接入（设计提案,未实现;统一三 adapter 接入用户配置的 MCP server）
- `18-runtime-guardrails-and-hitl.md` — Custom 与 ClaudeCode 的共享运行时，涵盖循环检测、悬空 tool_call 修复、Token 预算、Steering / Follow-up、三档审批和 SQLite 续跑。关键 Bash 命令始终要求人工批准。
- `19-pause-stop-and-long-tools.md` — 暂停/稳健中止、收尾屏障、编辑回滚、续接工具上下文、Bash 流式日志与后台任务抽屉。L3 `CommandScope` / `BackgroundTaskService` 管理进程生命周期；工具 `list_background_tasks` / `cancel_background_task` 管理本会话后台任务；Langfuse 记录控制与后台生命周期，内容仍须显式开启并脱敏。
- `20-local-sandbox-hardening.md` — 本地沙箱 P0 加固，包括 Bash 环境脱敏、路径逃逸匹配、文件真实路径校验、原子替换与并发配额。
- `22-external-agent-providers.md` — 外部 Provider 配置、原生会话、审批与 MCP 工具。阶段 1 通过 Codex app-server 和 Claude Agent SDK 接入。Node Bridge 位于 `scripts/provider-bridge/`。
  阶段 2 通过共享 ACP v1 stdio 客户端接入 Antigravity、Fx、Kiro 和 ACP Registry。ACP 客户端文件与终端回调复用工作区沙箱和命令作用域。
  阶段 3 通过原生 Python 客户端接入 OpenCode（HTTP REST + SSE v2/v1 与进程账本）和 Pi（严格 LF-JSONL RPC 与临时 MCP 扩展注入），并通过 `scripts/provider-bridge/` 的 Node Bridge 接入 Cursor（`@cursor/sdk`）与 Muse（`@muse-code/sdk`）。
  阶段 4 补齐 `src/shared/types.ts` 的外部 Provider 实体与增量 `StreamEvent` 类型，并在 `provider.probe`、`provider.turn`、`provider.mcp.call` 接入带凭据脱敏的 Langfuse 观测。
- `23-skills-management.md` — Skills 统一管理与多目标分发（SSOT 中心仓 `<dataDir>/skills/`、`Skill × Target` 跨平台 Junction/Symlink/Copy 勾选矩阵、未纳管扫描导入/忽略、远程仓库发现与检查更新，以及 `agenthub-builtin` 运行时 `<available_skills>` 注入与 `read_skill` 只读工具）。
- `24-workflow-orchestration.md` — 全局事件 WebSocket 传输与 Workflow 画布编排设计。
- `26-conversation-default-workflow-dispatch.md` — 绑定会话默认按编排发送，支持临时切回普通对话、附件与引用透传、运行防重及停止。
- `27-conversation-at-mention.md` — 会话内 `@Agent` 单轮直连，首个有效提及优先于默认编排和主 Agent，后续消息恢复原模式。
- [28-inter-agent-output.md](./specs/28-inter-agent-output.md) — 跨 Agent 输出获取与协作
- [29-parallel-worktree-and-interaction.md](./specs/29-parallel-worktree-and-interaction.md) — 并行 Worktree 隔离与 Agent 双向交互
- [30-chat-ui-and-multimodal.md](./specs/30-chat-ui-and-multimodal.md) — 对话 UI 重构与图片多模态全链路
- [31-shared-chat-history.md](./specs/31-shared-chat-history.md) — 同一会话中跨 Agent 的历史交接
- [32-long-context.md](./specs/32-long-context.md) — 长对话的共享摘要、最近原文与检索

### `skills/`（可复用开发任务模板）

几类「会反复做」的扩展任务,各一份步骤化指南(附 file:line + 抄哪个现成例子),目录说明见 `skills/README.md`。

- `add-adapter.md` — 新增一个 Adapter（接入新 agent 平台）
- `add-tool.md` — 新增一个工具（LLM 可调用的 function）
- `add-message-part.md` — 新增一种 MessagePart 类型
- `add-artifact-type.md` — 新增一种 Artifact 类型

---

## 9. 文档维护

- 专题开发文档统一放在 [specs/](./specs/)，优先更新已有规格，独立专题按现有编号顺延并更新 §8 索引。项目概览放在 [docs/OVERVIEW.md](./docs/OVERVIEW.md)。
- specs 与代码冲突时，**以 spec 为准**，先改代码或改 spec（选你认为对的，但要写明）
- 修改架构原则（§3）或安全约束（§5）必须经过讨论，不可单方面提交
- 本文档与 specs 不堆砌历史决策记录，过时内容直接删除（git log 是历史的归宿）
