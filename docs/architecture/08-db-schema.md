# Spec 08 — 数据库 Schema

> Drizzle ORM + SQLite。本 spec 描述 9 张表的字段、索引、外键级联策略，是 Spec 01 实体的物理映射。**修改字段需先讨论。**
>
> 7 张「业务表」（agents / conversations / messages / artifacts / workspaces / attachments / agent_runs）映射 Spec 01 的 7 个实体；`conversation_context_summaries` 是上下文压缩基础设施表；`app_settings` 是单行配置表，不对应实体。

源文件：`src/db/schema.ts`

---

## 设计原则

1. **SQLite 本地文件数据库**，单进程读写，文件位于 `.agenthub-data/agenthub.db`（gitignored）
2. **timestamps 用 `INTEGER` 存 unix ms**（不用 ISO 字符串，省存储 + 比较快）
3. **结构化列用 JSON 文本**（drizzle 的 `text(..., { mode: 'json' })`）。SQLite 不支持原生 JSON 列约束，依赖应用层 zod / 类型校验
4. **boolean 用 `INTEGER 0/1`**（drizzle `mode: 'boolean'`）
5. **外键 + cascade**：会话是 aggregate root，删除时级联清掉 messages / artifacts / workspaces / attachments / agent_runs / conversation_context_summaries
6. **关系通过 ID 字段维护**。工作流节点尝试与 Provider 会话绑定使用 Spec 24 定义的多列唯一约束。

---

## 1. agents

```ts
agents {
  id              text PK           // ag_<nanoid>
  name            text NOT NULL
  avatar          text NOT NULL     // emoji 字面量 or URL
  description     text NOT NULL
  capabilities    text JSON         // string[]
  system_prompt   text NOT NULL
  adapter_name    text NOT NULL     // 'claude-code'|'codex'|'custom'|'mock'
  provider_instance_id text NULL   // FK provider_instances ON DELETE SET NULL
  provider_options_json text NOT NULL DEFAULT '{}'
  model_provider  text              // 仅 adapter_name='custom' 时填
  model_id        text              // 同上
  api_key         text              // 该 agent 单独的 key；NULL 走 env
  api_base_url    text              // 该 agent 单独的 endpoint；NULL 走 SDK 默认
  tool_names      text JSON         // string[]，引用 Spec 07
  is_builtin      int  bool default 0
  is_orchestrator int  bool default 0
  supports_vision int  bool default 0
  created_at      int  NOT NULL
}
```

**约束**：
- `adapter_name='custom'` 时 `model_provider` + `model_id` 必填；`adapter_name='claude-code' | 'codex'` 时 `model_provider=NULL`，`model_id` 可选
- `is_builtin=1` 的 agent 可修改、不可删除（service 层 enforce）
- `api_key` 优先级高于 env var；按 provider / adapter 路由：`deepseek→DEEPSEEK_API_KEY` / `openai→OPENAI_API_KEY` / `volcano-ark→ARK_API_KEY` / `anthropic→ANTHROPIC_API_KEY` / `codex→CODEX_API_KEY 或 OPENAI_API_KEY` / `openai-compatible→per-agent only`
- `api_base_url` 非空时（Claude Code adapter），`api_key` 作为 `ANTHROPIC_AUTH_TOKEN` 传 SDK；`ANTHROPIC_BASE_URL` 设为 `api_base_url`；同时清空 `ANTHROPIC_API_KEY` 防覆盖（详见 Spec 05 ClaudeCodeAdapter）
- `api_base_url` 非空时（Codex adapter），作为 `@openai/codex-sdk` 的 `baseUrl` 传入；`api_key` 作为 SDK `apiKey`（内部 `CODEX_API_KEY`）传入；endpoint 必须支持 Codex/Responses，DeepSeek 等 Chat Completions-only endpoint 走 Custom adapter
- `model_provider='openai-compatible'` 时（Custom adapter），`api_key` 与 `api_base_url` 必填；`api_base_url` 作为 OpenAI SDK `baseURL` 传入，endpoint 必须支持 Chat Completions

**索引**：无（agent 数量小，全表扫描可接受）

---

## 2. conversations

群聊使用 `conversations.bot_group_json` 存成员身份快照及默认回复者。运行时 `agent_runs.bot_member_json` 和 `workflow_runs.bot_member_json` 携带执行身份，`messages.bot_id`、`messages.bot_name` 标记实际发言者。字段均为可空 TEXT，通过启动迁移补齐。

`bot_profile_json TEXT` 存储 Bot 头像与职责。历史记录默认 NULL。模型和推理强度写入原有会话级 runtime_overrides_json，权限复用 approval_mode。

`is_bot INTEGER NOT NULL DEFAULT 0` 由 SQLite bootstrap 兼容迁移。Bot 复用会话生命周期，编排型 Bot 的 `workflow_id` 指向发布时生成的独立副本。

```ts
conversations {
  id                       text PK           // conv_<nanoid>
  title                    text NOT NULL
  mode                     text NOT NULL     // 'single'|'group'
  agent_ids                text JSON         // string[]
  pinned_message_ids       text JSON         // string[]，default '[]'
  archived                 int  bool default 0
  fs_write_approval_mode   text NOT NULL default 'review'  // 兼容旧客户端
  approval_mode            text NOT NULL default 'ask'    // 'ask'|'auto'|'full'
  run_token_budget         int                            // null 继承全局预算
  created_at               int  NOT NULL
  updated_at               int  NOT NULL
}
INDEX idx_conv_updated ON (updated_at)
```

**约束**：
- `mode='single'` 时 `agent_ids.length === 1`，`group` 时 `>= 2`
- 群聊里 `is_orchestrator=1` 的 agent 最多 1 个（service 层 enforce）
- `approval_mode`：详见 Spec 18。迁移时旧 `review` 对应 `ask`，旧 `auto` 对应 `full`。
- `pinned_message_ids` 上限 5（`PIN_LIMIT_PER_CONVERSATION`，service 层 enforce）；toggle 时**不**更新 `updated_at`（pin 不算「会话活跃」）。UI 入口见 Spec 09

**索引说明**：`idx_conv_updated` 用于侧边栏「按最近活跃排序」列表。

---

## 3. messages

```ts
messages {
  id                  text PK           // msg_<nanoid> / msg_err_<nanoid>
  conversation_id     text NOT NULL  FK→conversations.id  ON DELETE CASCADE
  role                text NOT NULL     // 'user'|'agent'|'system'
  agent_id            text  FK→agents.id  (no cascade)
  parts               text JSON         // MessagePart[]，见 Spec 03
  status              text NOT NULL     // 'streaming'|'complete'|'error'|'aborted'
  parent_message_id   text              // 引用回复目标（同会话内自由引用，不建外键以容忍删除）
  mentioned_agent_ids text JSON         // string[]，default '[]'
  run_id              text              // 关联 agent_runs.id（不建外键，agent run 删除不影响消息保留）
  created_at          int  NOT NULL
}
INDEX idx_messages_conv_created ON (conversation_id, created_at)
```

**约束**：
- `role='agent'` 时 `agent_id` 必填
- `parts` 是数组，类型见 Spec 03（每种 part 的字段）

**特殊 ID 命名**：错误降级消息 ID 用 `msg_err_<nanoid>` 前缀（由 `AgentRunner.emitErrorVisualisation` 生成），便于日志区分。

**索引说明**：`idx_messages_conv_created` 是 hot path —— `MessageList` 拉取一个会话的全部消息按时间排。

---

## 4. artifacts

```ts
artifacts {
  id                  text PK           // art_<nanoid>
  conversation_id     text NOT NULL  FK→conversations.id  ON DELETE CASCADE
  type                text NOT NULL     // 'web_app'|'code_file'|'diff'|'document'|'image'|'ppt'|'project'
  title               text NOT NULL
  content             text JSON NOT NULL // ArtifactContent，见 Spec 04
  version             int  NOT NULL default 1
  parent_artifact_id  text              // 版本链（v2 引用 v1），不建外键
  created_by_agent_id text NOT NULL FK→agents.id
  created_at          int  NOT NULL
}
INDEX idx_artifacts_conv ON (conversation_id)
```

**索引说明**：`ArtifactLibrary` 列表 + 单会话 artifact 卡片渲染都走这个索引。

---

## 5. workspaces

```ts
workspaces {
  id              text PK              // ws_<nanoid>
  conversation_id text NOT NULL UNIQUE FK→conversations.id  ON DELETE CASCADE
  root_path       text NOT NULL        // 绝对路径，新沙箱默认 ~/.agenthub/workspaces/<conversationId>/
  mode            text NOT NULL default 'sandbox'  // 'sandbox' | 'local'
  bound_path      text                 // mode='local' 时填，绝对路径；sandbox 时为 null
  created_at      int  NOT NULL
}
```

**1:1 与 conversations**：`UNIQUE(conversation_id)` 保证。

**mode 语义**（详见 Spec 01 + Spec 07）：
- `sandbox`：bash / fs_read / fs_write 的 cwd 用 `root_path`（隔离目录），强制 100MB / 1000 文件配额
- `local`：cwd 用 `bound_path`（用户本机真实目录），不强制配额

**物理目录**：DB 行删除时 cascade 由 SQLite 处理；`root_path` 目录由 `conversation-service.deleteConversation` 手动 `rmSync(...)` 清除（容错：失败仅 warn）。`bound_path` 不删（那是用户的真实项目）。

---

## 6. attachments

```ts
attachments {
  id              text PK              // att_<nanoid>
  conversation_id text NOT NULL FK→conversations.id  ON DELETE CASCADE
  kind            text NOT NULL        // 'image'|'file'
  file_name       text NOT NULL
  file_path       text NOT NULL        // 相对 workspace.root_path，例如 'attachments/<id>-<filename>'
  size            int  NOT NULL
  mime_type       text NOT NULL
  created_at      int  NOT NULL
}
INDEX idx_attachments_conv ON (conversation_id)
```

**约束**：
- `file_path` 始终在 `workspace.rootPath` 子树内（防越权，由上传 handler enforce）
- 单会话上限：100MB / 1000 文件（详见 CLAUDE.md §5.3）

**与 Message 的关系**：发消息时把附件 ID 传给 `sendMessage`，service 把每个附件转成对应的 `image_attachment` / `file_attachment` MessagePart 塞到 message.parts 里（见 Spec 03）。附件本身不删除，可被多条消息引用。

---

## 7. agent_runs

```ts
agent_runs {
  id                  text PK           // run_<nanoid>
  conversation_id     text NOT NULL FK→conversations.id  ON DELETE CASCADE
  agent_id            text NOT NULL FK→agents.id
  trigger_message_id  text              // 可空：错误降级 run 没有触发消息
  status              text NOT NULL     // 'queued'|'running'|'complete'|'failed'|'aborted'|'interrupted'
  state               text NOT NULL     // status 的运行时细化，另含 stopping、paused、waiting_signal、sleeping
  stop_reason         text              // Spec 18 运行终止原因
  request_id          text              // 同会话唯一，可空
  worktree_path       text              // Workflow 节点或独立委派的工作树目录
  rollback_snapshot_json text JSON      // 编辑/重生成前的消息、产物与关联 Run 快照
  paused_at           int               // 最近一次暂停时间
  checkpoint_json     text JSON
  trace_context_json  text JSON
  restart_count       int NOT NULL default 0
  wake_at             int
  input_attachment_ids_json text  // 委派和工作流节点显式选定的附件 ID，NULL 继承触发消息，[] 排除附件
  override_prompt     text
  output_schema_json text JSON          // 可选的 Draft 2020-12 Schema
  structured_output_json text JSON      // 已校验的提交值，SQL NULL 表示未提交
  parent_queue_run_id text
  waiting_signal_key  text              // 当前挂起步骤的信号键
  error               text              // failed 时存错误概要
  parent_run_id       text              // Orchestrator 派出的子 run 指向父 run
  usage               text JSON         // RunUsage：{ inputTokens, outputTokens, cacheCreationTokens, cacheReadTokens, lastInputTokens?, model? }；null = 该 run 未上报（mock / 中途失败）
  started_at          int  NOT NULL
  finished_at         int               // null = 仍在 running
}
INDEX idx_runs_parent ON (parent_run_id)
```

**索引说明**：`idx_runs_parent` 用于 DispatchPlanCard 聚合子 run 状态（按 parent_run_id 拿子 run 列表）。

**委派隔离** 每个 delegated_tasks 记录增加 isolation TEXT NOT NULL DEFAULT 'shared' 和可空的 worktree_path、worktree_branch、worktree_base_commit、worktree_result_json（TEXT）。子运行结束前在线程中收集提交与差异，结算事务保存结果及最多 20000 字节的补丁预览。取消不丢弃分支或提交。清理后按仓库和两个提交哈希续读。

**异步委派**：`delegated_tasks` 以任务 id 为主键。conversation_id、parent_run_id、唯一 child_run_id 级联删除。target_agent_id、task_prompt、mode、status、result_summary、created_at、finished_at 保存任务信息。delivery_status 从 pending 进入 queued、acknowledged 或 disposed，按父 Run 与投递状态索引。wake_item_id 关联共享的 run_message_queue 通知。

**持久化执行**：`run_steps` 保存模型与工具步骤并按 `(run_id, step_id)` 去重。`run_signals` 以 `(run_id, signal_key)` 去重信号，支持到期时间。`run_message_queue` 保存输入、附件 ID 与顺序，并用 `(conversation_id, request_id)` 去重。`tool_approvals` 关联待审批信号，`tool_approval_grants` 按会话、工具及精确作用域唯一。`app_settings.guardrails_config` 保存全局运行策略。表结构与状态详见 Spec 18 §11。

---

## 8. conversation_context_summaries

```ts
conversation_context_summaries {
  id                       text PK           // ctx_<nanoid>
  conversation_id          text NOT NULL FK→conversations.id ON DELETE CASCADE
  summary                  text NOT NULL     // 压缩后的长期上下文摘要
  covered_until_message_id text NOT NULL     // 摘要覆盖到的最后一条 message
  covered_until_created_at int  NOT NULL     // 对应 message.created_at，查询候选消息时用
  source_message_count     int  NOT NULL     // 本次参与压缩的 message 数
  token_estimate           int  NOT NULL     // summary 粗略 token 估算
  model_provider           text              // 生成摘要的 provider；启发式 fallback 时为 NULL
  model_id                 text              // 生成摘要的模型；启发式 fallback 时为 NULL
  created_at               int  NOT NULL
}
INDEX idx_context_summaries_conv_created ON (conversation_id, created_at)
```

**语义**：该表是上下文基础设施，不是聊天记录。用户聊天原文仍完整保留在 `messages` 表；summary 只在 LLM 上下文注入时消费。多次 compact 时保留历史 summary 行，读取时默认只取同一 conversation 最新一条。

**覆盖范围**：`covered_until_created_at` 之前且非 pinned 的普通历史可由 summary 代表；pinned messages 仍按 Spec 13 永远注入原文占位版本。

**为什么不放进 messages**：summary 不是用户/agent 发言，混进聊天消息会污染会话时间线、撤回/编辑语义和未读逻辑。UI 需要反馈时由 service 额外写一条 `role='system'` 的提示消息，但真实可消费摘要仍以本表为准。

---

## 9. app_settings

```ts
app_settings {
  id                  text PK             // 固定 'singleton'，单行表
  anthropic_api_key   text                // Anthropic / Claude Code 用
  anthropic_base_url  text                // 第三方网关（anyrouter 等）；非空时 anthropic_api_key 作 AUTH_TOKEN
  openai_api_key      text                // OpenAI provider
  deepseek_api_key    text                // DeepSeek provider
  ark_api_key         text                // 火山方舟 provider
  allow_cross_conversation_read int NOT NULL default 1
  companion_mode      text NOT NULL       // 'off' | 'lan' | 'tailnet'，默认 'off'
  mobile_device_token text                // 移动端 P0 设备 token；后续替换为 device_sessions
  deployment_publish_enabled int NOT NULL // boolean，默认 false
  deployment_publish_dir     text         // 外部静态发布目录，绝对路径
  deployment_public_base_url text         // 外部静态服务公开根 URL
  updated_at          int  NOT NULL
}
```

**为什么单行表**：本地单用户场景，全局只有一份 API 配置。建表是为了让用户走 UI 改而不是编辑 `.env.local`；用 KV 表会让每个 key 一行查询，反而麻烦。`id='singleton'` 是约定常量（`src/server/settings-service.ts:SINGLETON_ID`），insert / upsert 都走它。

**约束**：
- 所有字段可空。空 / 空串归一为 `NULL`（`settings-service.normalize` 处理）
- 与 `agents.api_key` / `agents.api_base_url` 不冲突：per-agent 字段优先级最高，本表是「全局兜底」
- **不**外键关联 agents（provider 与 agent 是多对多关系，agent 通过 `model_provider` / `adapter_name` 选 key）
- `deployment_publish_enabled=true` 只有在 `deployment_publish_dir` 与 `deployment_public_base_url` 均非空时才会让 `deploy_artifact` / `deploy_workspace` 尝试外部静态发布；否则仍只生成本地静态部署。

**Key 解析优先级**（详见 Spec 05「API key fallback」与 `agent-runner.ts:buildAdapterInput`）：

```
1. agents.api_key           — per-agent override（最高）
2. app_settings.<provider>  — 用户在设置面板自填
3. process.env.<PROVIDER>   — .env.local 兜底
4. ~/.claude/.credentials.json — 仅 Claude Code adapter 的 OAuth fallback；Codex adapter 默认使用 AgentHub 隔离的 `<dataDir>/codex-home`，不读取用户本机 `~/.codex`
```

`anthropic_base_url` 的解析同链：`agents.api_base_url` → `app_settings.anthropic_base_url` → `process.env.ANTHROPIC_BASE_URL` → SDK 默认。Codex 不读全局 base URL，只接受 per-agent `agents.api_base_url` 或 SDK 默认 endpoint，避免 CC Switch / 本机 `~/.codex` 配置影响 AgentHub。Custom `openai-compatible` 也不读全局 base URL，必须由 agent 自己携带 `api_base_url`。

**索引**：无（单行查询不需要）。

**桌面版（Electron）兼容**：本表是「全局 key」的唯一持久化点，**不**引入 keychain / safeStorage 等第三方存储，详见 CLAUDE.md §5.4 与 Spec 11。Electron 下 DB 文件位置改为 `app.getPath('userData')`，本表语义不变。

---

## Cascade 关系图

```
conversations  ─── CASCADE ──┬─► messages
                             ├─► artifacts
                             ├─► workspaces  (1:1)
                             ├─► attachments
                             ├─► agent_runs
                             └─► conversation_context_summaries

agents ──(no cascade)──── messages.agent_id
                          artifacts.created_by_agent_id
                          agent_runs.agent_id

app_settings.default_workflow_id ──(N:1, ON DELETE SET NULL)── workflows.id
```

**为什么 agents 不 cascade**：删除 agent 不应抹掉历史消息/产物（用户期望「已停用 agent」的灰态保留记录）。前端展示时检测 `agentId` 找不到 → 渲染 stub。

---

## JSON 列规范

所有 `text JSON` 列存的是 **trusted internal data**，由服务端写入，前端读出。不存任意用户输入；用户输入（message content / agent description）走单独的 text 列。

| 列 | 类型 | 说明 |
|---|---|---|
| `agents.capabilities` | `string[]` | 能力标签 |
| `agents.tool_names` | `string[]` | 引用 Spec 07 的工具名 |
| `conversations.agent_ids` | `string[]` | 参与的 agent |
| `conversations.pinned_message_ids` | `string[]` | 用户 pin 的消息 |
| `messages.parts` | `MessagePart[]` | 见 Spec 03 |
| `messages.mentioned_agent_ids` | `string[]` | @ 的 agent |
| `artifacts.content` | `ArtifactContent` | 见 Spec 04，按 type 分发的可辨联合 |

**修改 JSON 列结构时**：旧数据按旧 schema 解析仍合法（向后兼容），否则需要写 migration 脚本（见下节）。

---

## 迁移规范

**开发期**：直接 `pnpm db:push` 让 drizzle-kit 推 schema 到 SQLite。**注意**：drizzle-kit 对带 FK 的列类型变更有时会失败（SQLite 限制），此时写一次性 ALTER TABLE 脚本，命名格式 `src/db/migrate-<topic>.ts`（如 `migrate-add-read-attachment.ts`），用 `tsx src/db/migrate-xxx.ts` 跑。这些脚本跑完不删除（留作历史 + 用 `IF NOT EXISTS` 可重入）。

**生产期**：暂无（项目为本地运行）。如未来要 ship 给用户，应改用 drizzle-kit 的 generate + journal 模式。

---

## ID 前缀对照表

| 实体 | 前缀 | 例 |
|---|---|---|
| Agent | `ag_` | `ag_uQp4Vs8z` |
| Conversation | `conv_` | `conv_KbN6xq2L` |
| Message | `msg_` / `msg_err_` | `msg_xY3w...` |
| Artifact | `art_` | `art_OPbgvF9x` |
| Workspace | `ws_` | `ws_h7Ld...` |
| Attachment | `att_` | `att_qWeR...` |
| AgentRun | `run_` | `run_xT9m...` |
| ContextSummary | `ctx_` | `ctx_mN4p...` |
| ToolCall (内存中) | `call_` | `call_aBc...` |
| AppSettings | `'singleton'` | 不用 nanoid，固定字面量 |

ID 生成器统一在 `src/server/ids.ts`，nanoid 长度 12，URL-safe alphabet。`app_settings.id` 不走 nanoid，由 `settings-service.SINGLETON_ID` 直接写入。


## 后台任务（Spec 19）

Python bootstrap 幂等创建 `background_tasks`：`id`（PK）、`conversation_id`（FK → conversations，级联删除）、`source_run_id`、`source_call_id`、`kind`（bash/mcp）、`title`、`command_or_tool`、`status`（running/input_required/completed/failed/cancelled）、`log_path`、`result_json`、`error`、`trace_context_json`、`cancel_requested_at`、`created_at`、`updated_at`、`finished_at`。索引为 `(conversation_id, status, created_at DESC)`。恢复时本地运行中任务标记失败；关闭服务时回收托管的进程树。完整 DDL 见 Spec 19 §6.1。

## 外部 Provider 实例与会话

FastAPI 启动时迁移 `provider_instances`、`provider_sessions` 以及 agents 的 Provider 字段。实例包含配置及探测缓存。会话绑定以会话、Agent、实例三列唯一，相关实体删除时级联清理。字段及约束见 [Spec 22 §8](22-external-agent-providers.md#8-数据模型与持久化变更l1-sqlite)。
## 工作流持久化

后端使用 SQLite bootstrap 创建 Spec 24 定义的 `workflows`（含 `webhook_token`、`last_scheduled_at`）、`workflow_runs`（含 `parent_workflow_run_id`）与 `workflow_node_runs`（含 `worktree_path`、`gate_json`）。`conversations.workflow_id` 可为空，删除工作流时清除会话绑定。`provider_sessions` 的唯一键包含 `session_scope_key`，旧有绑定迁移至 `conversation`。`app_settings.workflow_agent_limit` 保存 Agent 并发上限，默认 3。`run_signals.workflow_request_id` 保存画布审批回应的唯一幂等键。

`app_settings.default_workflow_id` 保存可选的全局默认工作流。删除对应工作流时，SQLite 通过 `ON DELETE SET NULL` 清除引用。

## Agent 双向交互增量字段

- app_settings.allow_cross_conversation_write 为 INTEGER NOT NULL DEFAULT 0，对应设置 allowCrossConversationWrite。
- agent_runs.worktree_path 和 delegate_scope 为可空 TEXT，保存继承的工作目录与原生会话作用域。
- delegated_tasks.root_task_id、worktree_path、worktree_branch 为可空 TEXT。首次委派以自身 id 作为默认根任务。
- run_message_queue.agent_delivery_json 为可空 TEXT，记录 Agent 排队发送的输出约束和追问关系。request_id 对发送步骤及子问题通知分别去重。

## 独立 Bot 身份与长期记忆持久化

FastAPI bootstrap 幂等创建以下表与增量列，并在启动时执行 `recover_all_pending_file_ops` 与幂等迁移 `migrate_legacy_bots`：

- `bots`：`id` PK、`name`、`avatar`、`source_kind`（`agent` / `workflow`）、互斥的 `agent_id` / `workflow_id`（`CHECK(NOT (agent_id IS NOT NULL AND workflow_id IS NOT NULL))`）、`model_id`、`reasoning_effort`、`memory_enabled`、`revision`、`soul_hash`、`memory_hash`、`state`（`pending`/`active`/`archived`/`corrupted`）、`pending_file_op_json`、时间戳。
- `bot_chats`：`conversation_id` PK（FK → `conversations` CASCADE）、`bot_id`（FK → `bots` CASCADE）、`is_primary`；以部分唯一索引 `idx_bot_chats_primary ON bot_chats(bot_id) WHERE is_primary = 1` 保证每位 Bot 至多一个主聊天。
- `bot_group_members`：`(group_conversation_id, bot_id)` 联合主键，`(group_conversation_id, position)` 唯一，含可选 `fallback_snapshot_json` 保留缺失成员待修复快照。
- `bot_memory_grants`：`(bot_id, scope_kind, scope_id, node_id)` 主键；`scope_kind` 为 `group_chat`（`node_id=''`）或 `workflow_node`。仅显式允许时存在记录。
- `bot_run_contexts`：审计记录（`id` `brc_` 前缀、`root_run_id`、`trigger_message_id`、`conversation_id`、`node_path`、`bot_id`、`bot_name`、`bot_revision`、`soul_hash`、`memory_hash`、`memory_granted`、`entry_kind`、`model_id`、`omitted_memory_count`、`memory_load_warning`、`created_at`），不含正文、密钥与头像。
- `bot_migrations`：记录旧会话迁移映射、分类与差异报告。
- `workflow_runs.bot_snapshots_json` 冻结根运行启动时的可达 Bot 身份快照；`agent_runs.bot_context_id` 关联审计行。
- 可编辑正文存放于 `<dataDir>/bots/<botId>/SOUL.md` 与 `MEMORY.md`，由 `bot_files.py` 校验真实路径/符号链接/重解析点并以同目录临时文件原子替换；`workspace_utils.py` 禁止将受管目录绑定为聊天工作区或被工具访问。
