# Spec 24 — 可视化 Workflow 编排引擎与全站 WebSocket 传输层

> 状态：**Implemented（Phase 0–3 已落地）**
>
> 架构参考：
> - 传输层与画布同步协议：`D:\meitu\mvland-web`（`src/websocket/sdk/`、`src/websocket/workflow/`、`src/modules/workflow-editor/controllers/service/websocket/`）
> - 本机 Agent 调度与 Durable 编排语义：`D:\project\t3code`（`skills/t3-workflows/SKILL.md`）与本仓库 `docs/architecture/22-external-agent-providers.md`

---

## 1. 背景与目标

AgentHub 已在 `docs/architecture/22-external-agent-providers.md` 中打通本机外部 Coding Agent（Codex、Claude Code CLI、WorkBuddy、DSH `deepseek-harness`、OpenCode、Pi、Cursor、Muse、ACP Registry），并在前端具备 `@xyflow/react` 可视化画布雏形（`src/components/workflow/`、`src/stores/workflow-store.ts`）。

本规格解决两个核心问题：
1. **传输层升级**：将全站实时通信从 SSE（`/api/stream`）统一替换为 **WebSocket**（借鉴 `mvland-web` 的「基础 SDK + 业务 Adapter」双层架构），同时承载 IM 实时事件流与 Workflow 画布的高频双向操作。
2. **自研轻量 `WorkflowEngine`**：不引入 LangGraph 驱动动态画布，基于 Python `asyncio` + SQLite 自研可控、可单测、支持断点续跑的 DAG 编排引擎，直接复用 L3 `AgentRunner` 调度所有本机外部 Agent 与内置 Agent。

### 核心产品模型（三层解耦）

- **全局工作流库（`workflows`）**：用户可在画布页创建、编辑、管理多条可复用编排模板。
- **对话框按需绑定（`conversations.workflow_id`）**：不同对话框可选择绑定不同的默认编排（也可不绑定，按普通 IM 单聊/群聊使用），或在聊天中按需触发指定编排。
- **独立运行实例（`workflow_runs`）**：同一工作流模板可在多个对话框中并发运行，各自继承对应对话框的 Workspace（本地仓库/沙箱）与审批策略，互不干扰。

---

## 2. 五层架构映射（遵守 `CLAUDE.md §3.1`）

```text
L5 UI 组件（Next.js 16 + React 19）
   ├─ IM 会话页（单聊 / 群聊 / 审批 / 产物预览）
   └─ Workflow 画布页（节点编辑 / 整图运行 / 单节点调试 / 节点日志与审批抽屉）
          ↑↓
L4 State + Transport（前端状态与双通道 WebSocket）
   ├─ 通用基础 SDK：src/lib/ws/websocket-client.ts
   │    └─ 状态机 · request/response(id↔refId) · 超时 · 自动重连 · initialize
   ├─ 全局事件 Adapter：src/lib/ws/global-events-ws.ts  → WS /api/ws/events（替代原 SSE）
   └─ 画布业务 Adapter：src/lib/ws/workflow-ws-service.ts → WS /api/ws/workflows/{workflowId}
          ↑↓  FastAPI 原生 WebSocket（前端直连 FastAPI 端口，绕开 Next.js WS 代理坑）
L3 Application Services（backend/app/）
   ├─ routers/ws.py（统一 WebSocket 路由，替代 routers/stream.py）
   ├─ EventBus（现有不变：seq 编号、环形缓冲、replay_since）
   ├─ WorkflowEngine（新增：DAG 校验 · 拓扑并行调度 · 模板/条件求值 · Checkpoint · 并发池）
   ├─ AgentRunner（现有复用：Run 生命周期 · HitlApprovalService · ask_user · MCP）
   └─ WorktreeCoordinator（Phase 2：并行写代码节点的 Git Worktree 隔离与回收）
          ↑↓  AgentPlatformAdapter.stream(inp, abort_event)
L2 Agent Platform Adapters（零改造直接复用）
   └─ ExternalProviderAdapter（Codex / Claude Code CLI / DSH / OpenCode / Pi / Cursor / Muse / ACP）
      + CustomAgentAdapter / ClaudeCodeAdapter / MockAdapter
          ↑↓
L1 Persistence（SQLite + 文件系统）
   ├─ workflows / workflow_runs / workflow_node_runs（新增 3 表）
   ├─ conversations.workflow_id（新增可选外键）
   └─ provider_sessions.session_scope_key（扩展唯一键，实现并行节点原生线程隔离）
```

> **规范同步范围（落地前需同步更新）**：
> - `CLAUDE.md §2` & `§3.1`：流式传输从 SSE 更新为 WebSocket（保留「IM 群聊委派仍用 LangGraph」不变）。
> - `openspec/project.md` 与 `docs/architecture/02-stream-events.md`：传输层编码更新为 WebSocket 帧协议，`StreamEvent` 联合类型与 `lastEventId` 断线补发语义保持不变。

---

## 3. 全站 WebSocket 传输协议（对标 `mvland-web`）

### 3.1 统一帧格式（全链路 `camelCase`，不做双字段兼容）

```typescript
// Client → Server 请求帧
export interface WsRequestFrame<T = Record<string, unknown>> {
  type: 'request'
  id: string              // 客户端生成的唯一请求 ID（nanoid）
  method: string          // 如 'init' | 'element.batch' | 'workflow.run'
  data: T
  timestamp: number
}

// Server → Client 响应帧
export interface WsResponseFrame<T = unknown> {
  type: 'response'
  refId: string           // 对应 WsRequestFrame.id
  method: string
  code: number            // 0 表示成功；非 0 为业务/协议错误码
  message: string
  data?: T
  timestamp: number
}

// Server → Client 主动推送帧
export interface WsNotificationFrame<T = unknown> {
  type: 'notification'
  method: string          // 如 'stream.event' | 'node.event' | 'canvas.patch'
  eventId?: string        // 全局事件流携带 EventBus seq 游标（<bootId>-<seq>）
  data: T
  timestamp: number
}
```

### 3.2 通用基础 SDK（`src/lib/ws/websocket-client.ts`）

严格不导入任何业务模块，负责：
- **状态机**：`disconnected → connecting → initializing → ready → reconnecting`
- **强初始化门禁**：首次建连与每次自动重连成功后，必须先完成 `initialize({ request })` 才进入 `ready`；未 `ready` 时拒绝普通业务 `request()`。
- **请求匹配与超时**：维护 `pendingRequests: Map<string, PendingEntry>`，断线时统一 reject 在途请求；默认请求超时 15s（可单次覆盖）。
- **重连与心跳**：指数退避重连（1s → 10s 上限），监听 `online` 与 `visibilitychange` 快速恢复；心跳间隔 15s（`ping`/`pong` 或应用层心跳帧）。
- **直连地址发现**：前端通过 `GET /api/health` 获取 FastAPI 端口（`backendPort`），本地开发与 Electron 桌面版均直连 `ws://127.0.0.1:<port>/api/ws/...`，避免 Next.js `rewrites` 代理 WS Upgrade 不稳定的问题。
- **优雅关闭**：后端在 `FastAPI` lifespan shutdown 时主动向所有活跃 WS 连接发 Close(1001) 并释放订阅，避免进程退出挂死。

### 3.3 双通道分工

#### 通道 1：全局事件 WS（`WS /api/ws/events`）
- 替代 `src/components/stream-provider.tsx` 中的 `EventSource('/api/stream')`。
- `initialize` 发送 `{ method: 'init', data: { lastEventId } }`：
  - 服务端在同一同步临界区内调用 `event_bus.replay_since(lastEventId)` 并注册订阅；
  - 若可补发，先按序推缺失的 `stream.event` 通知再返回 `init` 响应 `{ mode: 'replay', latestEventId }`；
  - 若缺口过大或服务重启，返回 `{ mode: 'resync', latestEventId }`，前端执行现有 `resyncFromSnapshot()` 逻辑。
- 推送 `method: 'stream.event'`，承载全部现有 `StreamEvent` 以及工作流全局摘要事件（侧栏运行中徽标、后台审批提醒）。

#### 通道 2：画布专用 WS（`WS /api/ws/workflows/{workflowId}`）
- 进入某工作流画布时建连，切换/离开画布时 `disconnect()`。
- **`init` 握手**：返回 `{ workflow, revision, activeRun, nodeRuns, availableAgents, providerSnapshots }`。
- **操作队列（对标 `mvland-web`）**：
  - 画布节点/连线的增删改先进入客户端 `pending` 队列，按短窗口（如 80ms）合并去重后通过 `element.batch` 发送；
  - 每次批次携带 `clientOpId`（幂等键）与 `baseRevision`（乐观锁版本）；
  - 断线时把在途 `pushing` 回退到 `pending` 并递增 `activeOperationRequestSequence`，防止旧连接延迟回调误清队列。

#### 画布 WS Method 清单

| 方向 | 帧类型 | Method | 关键载荷 |
|---|---|---|---|
| C → S | `request` | `init` | `{ workflowId, clientId? }` → 返回全量画布、`revision`、运行态与日志游标、可用 Agent |
| C → S | `request` | `element.batch` | `{ clientOpId, baseRevision, ops: CanvasOp[] }` → 返回 `{ revision }` |
| C → S | `request` | `workflow.meta.update` | `{ name?, description?, baseRevision?, clientOpId? }` → 返回 `{ revision }` |
| C → S | `request` | `workflow.run` | `{ idempotencyKey, conversationId?, workspacePath?, input }` → 返回 `{ runId }` |
| C → S | `request` | `node.run` | `{ idempotencyKey, runId?, nodeId, inputOverride? }` → 单节点调试/重跑 |
| C → S | `request` | `run.control` | `{ runId, action: 'pause' \| 'resume' \| 'cancel' \| 'steer', nodeId?, text? }` |
| C → S | `request` | `approval.respond` | `{ idempotencyKey, approvalId, decision, editedArgs?, answers? }` |
| S → C | `notification` | `canvas.patch` | `{ revision, ops, sourceClientId }`（多标签页同步，忽略自身 `clientId`） |
| S → C | `notification` | `run.status` | `{ runId, status, error?, updatedAt }` |
| S → C | `notification` | `node.event` | `{ runId, nodeId, attempt, kind, payload }`（节流后的节点状态/流式文本/工具/审批/产物） |

---

## 4. 数据模型（L1 SQLite）

### 4.1 新增表结构

```sql
CREATE TABLE IF NOT EXISTS workflows (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  version INTEGER NOT NULL DEFAULT 1,
  revision INTEGER NOT NULL DEFAULT 0,
  nodes_json TEXT NOT NULL DEFAULT '[]',
  edges_json TEXT NOT NULL DEFAULT '[]',
  webhook_token TEXT,                          -- Phase 3 Webhook HMAC 鉴权令牌
  last_scheduled_at INTEGER,                   -- Phase 3 Cron 分钟级去重游标
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_runs (
  id TEXT PRIMARY KEY,
  workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
  conversation_id TEXT REFERENCES conversations(id) ON DELETE SET NULL,
  idempotency_key TEXT UNIQUE,
  trigger_type TEXT NOT NULL DEFAULT 'manual', -- 'manual' | 'message' | 'schedule' | 'webhook' | 'sub_workflow' | 'single_node'
  status TEXT NOT NULL,                        -- 'queued' | 'running' | 'paused' | 'waiting_approval' | 'completed' | 'failed' | 'cancelled' | 'interrupted'
  workspace_path TEXT NOT NULL,
  workspace_mode TEXT NOT NULL DEFAULT 'sandbox', -- 'sandbox' | 'local'
  graph_snapshot_json TEXT NOT NULL,           -- 启动瞬间冻结的 nodes/edges 快照
  input_json TEXT NOT NULL DEFAULT '{}',
  context_json TEXT NOT NULL DEFAULT '{}',     -- { [nodeId]: NodeOutputSummary }
  parent_workflow_run_id TEXT REFERENCES workflow_runs(id) ON DELETE SET NULL, -- Phase 3 sub_workflow 父实例
  error TEXT,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  ended_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_workflow_runs_wf ON workflow_runs(workflow_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_workflow_runs_conv ON workflow_runs(conversation_id, created_at DESC);

CREATE TABLE IF NOT EXISTS workflow_node_runs (
  id TEXT PRIMARY KEY,
  workflow_run_id TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
  node_id TEXT NOT NULL,
  node_kind TEXT NOT NULL,                     -- 'start' | 'agent' | 'condition' | 'output' | 'human_gate' | 'script' | 'loop' | 'sub_workflow'
  attempt INTEGER NOT NULL DEFAULT 1,
  idempotency_key TEXT UNIQUE,
  status TEXT NOT NULL,                        -- 'pending' | 'queued' | 'running' | 'waiting_approval' | 'completed' | 'failed' | 'skipped' | 'cancelled' | 'interrupted' | 'stale'
  agent_id TEXT REFERENCES agents(id) ON DELETE SET NULL,
  agent_run_id TEXT,                           -- 关联 agent_runs.id
  provider_session_id TEXT,                    -- 关联 provider_sessions.id
  worktree_path TEXT,                          -- Phase 2 并行编码节点独立 worktree 路径
  input_hash TEXT,                             -- 渲染后输入的 SHA-256，用于判定缓存/幂等
  input_snapshot_json TEXT NOT NULL DEFAULT '{}',
  output_json TEXT,                            -- { text, json?, artifactIds?, branch?, usage? }
  gate_json TEXT,                              -- Phase 3 human_gate 审批状态与决策结果
  error TEXT,
  started_at INTEGER,
  ended_at INTEGER,
  UNIQUE(workflow_run_id, node_id, attempt)
);
CREATE INDEX IF NOT EXISTS idx_wf_node_runs_run ON workflow_node_runs(workflow_run_id, node_id);
```

### 4.2 现有表增量迁移

1. **`conversations`**：新增 `workflow_id TEXT REFERENCES workflows(id) ON DELETE SET NULL`。
2. **`provider_sessions`**（**关键：修复并行节点线程冲突**）：
   - 现有唯一约束为 `UNIQUE(conversation_id, agent_id, provider_instance_id)`；
   - 新增列 `session_scope_key TEXT NOT NULL DEFAULT 'conversation'`；
   - 重建唯一约束为 `UNIQUE(conversation_id, agent_id, provider_instance_id, session_scope_key)`；
   - 普通 IM 对话沿用 `'conversation'`（100% 向后兼容），工作流节点使用隔离 scope（见 §5.1）。

---

## 5. 线程隔离、资源隔离与幂等执行（核心工程约束）

### 5.1 线程与进程隔离

1. **Native Provider 线程隔离（Codex / Claude Code / DSH / ACP）**
   - 默认每个 `agent` 节点使用独立 `session_scope_key = "wf:<workflowRunId>:<nodeId>"`，确保**即使两个并行节点绑定了同一个本机 Codex 或 Claude Code Agent，也各自拥有独立的 `provider_sessions` 记录与独立的底层原生线程**，绝不串上下文。
   - **显式线程复用**：节点配置支持 `threadMode: 'isolated' | 'reuse'` 与 `reuseFromNodeId?: string`。
     - 启用 `reuse` 时，静态图校验器（`graph_validator.py`）**强制校验**：`reuseFromNodeId` 必须是当前节点的**严格上游祖先**，且**不允许两个并行分支同时复用同一个上游线程**（否则校验报错拒绝运行）。
     - 运行时通过复制/引用上游节点的 `session_scope_key` 与 `native_thread_id` 实现原生续聊。
2. **子进程、取消信号与命令作用域隔离**
   - 每个运行中的节点持有独立的 `asyncio.Event`（`node_abort_event`）和独立的 `CommandScope`；
   - 取消单个节点或单节点超时，只中止该节点的 `AgentRun` 和子进程树，不误杀兄弟并行节点；
   - 取消整条 `WorkflowRun` 时，广播 `run_abort_event` 并级联触发所有活跃节点的 `node_abort_event`，等待子进程收尾屏障完成后标记 `cancelled`。
3. **Workspace 写盘与 Git Worktree 隔离**
   - **全局本机 Agent 并发池**：引擎维护 `asyncio.Semaphore(MAX_CONCURRENT_LOCAL_AGENTS)`（默认 3，可在设置中调整），超出时节点处于 `queued` 状态排队等待，避免同时启动多个重型 CLI 进程耗尽内存。
   - **Phase 1 并发写盘保护**：同一 `workspace_cwd` 下的多个并行 `agent` 节点若均开启写工具（`allowTools=true` 且非只读模式），引擎按 `workspace_cwd` 加写互斥锁（或串行化排队并在 UI 提示「等待工作区写锁」），防止两个本机 Agent 同时改坏同一个文件。
   - **Phase 2 Git Worktree 自动隔离**：当节点配置 `workspaceStrategy: 'worktree'`（且目标目录为 Git 仓库）时，引擎在 `.agenthub-data/worktrees/<runId>/<nodeId>` 创建独立 worktree 与临时分支 `agenthub/wf-<runId>-<nodeId>`；节点完成后记录 `diff`/commit 元数据供汇总节点消费，整条 Run 结束后按策略清理 worktree。

### 5.2 幂等执行与断点续跑

1. **全链路请求幂等（防网络抖动与 WS 重连重复触发）**
   - `workflow.run`、`node.run`、`approval.respond` 必带客户端生成的 `idempotencyKey`；
   - 服务端利用 SQLite `UNIQUE(idempotency_key)` 约束：相同 `idempotencyKey` 重复到达时，**直接返回已创建的 `runId` / 节点记录，不重复创建、不重复派发本机 Agent**；
   - `element.batch` 使用 `clientOpId` 在内存 LRU 窗（最近 500 条）去重，配合 `baseRevision` 乐观锁防止重放覆盖更新。
2. **图快照冻结（`graph_snapshot_json`）**
   - `WorkflowRun` 启动瞬间将当时的 `nodes` 和 `edges` 冻结写入 `workflow_runs.graph_snapshot_json`。
   - 用户在运行期间继续拖动/修改画布，只更新 `workflows` 表，**不影响正在运行的 `WorkflowRun` 拓扑**。
3. **节点级 CAS 抢占与原子落库（At-Most-Once 调度）**
   - 节点派发前必须在 SQLite 事务中执行条件更新：
     `UPDATE workflow_node_runs SET status = 'running', started_at = ? WHERE id = ? AND status IN ('pending', 'queued')`
     仅当 `rowcount == 1` 时才真正调用 `AgentRunner`，彻底杜绝并发竞态导致的重复执行。
   - 节点结束时在单事务内原子更新 `workflow_node_runs`（`status`、`output_json`、`ended_at`）与 `workflow_runs.context_json`，确保 Checkpoint 与节点记录严格一致。
4. **断点续跑（`resume`）与单节点重跑（`node.run`）**
   - **`resume`**：读取 `workflow_node_runs` 最新 `attempt`，跳过所有 `status == 'completed'` 或 `'skipped'` 的节点，仅对 `failed` / `interrupted` / `pending` 节点创建新 `attempt` 继续推进。
   - **单节点重跑（`node.run`）**：为目标节点创建 `attempt + 1`（保留历史 `attempt` 便于对比），执行完成后自动将该节点的所有下游节点标记为 `stale`（高亮提示「上游已更新，需重跑」），不自动误触发高成本下游调用，由用户决定是否继续向下游传播。
5. **服务重启自愈（Startup Recovery）**
   - FastAPI 启动时扫描 `workflow_runs` 中 `status IN ('queued', 'running', 'waiting_approval')` 的记录，以及对应未终结的 `workflow_node_runs`，统一置为 `interrupted`（`error = 'server_restarted'`），不留僵尸状态，前端打开画布可直接一键 `resume`。

---

## 6. 关键边界细节与安全约束

1. **条件分支汇聚（Join 语义）**
   - `condition` 节点按表达式或 LLM Router 结果仅激活命中的出边（`true` / `false`），未命中支路上的下游节点标记为 `skipped`；
   - **汇聚节点触发条件**：仅当**所有入边上游节点均进入终态**（`completed` 或 `skipped`）时才评估触发：
     - 至少一条入边上游为 `completed` → 正常触发汇聚节点，上下文只注入实际 `completed` 的上游输出；
     - 所有入边上游均为 `skipped` → 当前节点级联标记为 `skipped` 并继续向下传播。
2. **审批挂起与超时计时器暂停**
   - 本机 Agent 触发写盘/Bash 审批或 `ask_user` 时，节点状态切为 `waiting_approval`；
   - **处于 `waiting_approval` 期间暂停节点执行超时计时**，审批通过后继续累计剩余超时预算，防止人工确认耗时导致误判超时。
3. **失败传播策略**
   - 节点失败默认触发 `fail_fast`：整条 `WorkflowRun` 进入 `paused`（或 `failed`）状态，不再派发新下游节点，但**等待已启动的兄弟并行节点自然收尾或由用户手动取消**，保留全部已完成节点结果供修复后 `resume`。
4. **安全表达式与模板渲染（遵守 `CLAUDE.md §5.1`）**
   - `condition` 节点**严禁使用 `eval()` / `exec()`**；使用 Python `ast.parse` 白名单求值器（仅允许常量、字典/属性读取、`== != > >= < <= in and or not`、白名单安全内置函数 `len`），深度与步数受限。
   - Prompt 模板 `{{nodeId.text}}` / `{{nodeId.json.field}}` 在引用不存在或被 `skipped` 的节点时，支持显式默认值语法 `{{nodeId.text | default('')}}`；无默认值且缺失时返回明确错误而非静默注入 `"None"`。
5. **流式事件节流**
   - 节点内部 `part.delta` / `tool.output.delta` 在桥接为画布 `node.event` 前按 80ms 窗口合并（复用现有 `stream-batcher` 思路），避免多个并行本机 Agent 同时高频输出拖垮 React Flow 渲染帧率。

---

## 7. 自研 `WorkflowEngine` 模块划分（`backend/app/workflow/`）

| 文件 | 职责 | 可测性 |
|---|---|---|
| `graph_validator.py` | DAG 环检测、受控 `loop` 回边规划、节点 Schema 校验、并行线程复用冲突校验、子工作流防递归环 | 纯函数，100% 单元测试 |
| `template_eval.py` | Prompt 模板渲染 + `condition` / `loop` 安全 AST 白名单求值器 | 纯函数，100% 单元测试 |
| `cron.py` | 标准 5 字段 Cron 表达式解析、匹配与下次触发时间推算 | 纯函数，100% 单元测试 |
| `repository.py` | `workflows` / `workflow_runs` / `workflow_node_runs` SQLite 读写、CAS 状态跃迁、`human_gate` 与 Webhook 令牌 | SQLite 内存库单测 |
| `node_executors.py` | `start` / `agent` / `condition` / `output` / `human_gate` / `script` / `loop` 执行器 | MockAdapter 集成测 |
| `worktree.py` | 并行编码节点 Git Worktree 自动隔离、快照提交与回收（`WorktreeCoordinator`） | Git 仓库集成单测 |
| `workflow_engine.py` | DAG 调度主循环、并发池、Join/Skip 传播、`loop` 回卷、`sub_workflow` 子编排、暂停/续跑/单节点重跑、启动自愈 | 完整状态机单测 |
| `triggers.py` | Cron 后台轮询调度器、Webhook 鉴权触发、IM `/workflow <名称>` 斜杠命令解析与启动 | 路由集成单测 |
| `ws_hub.py` | 管理 `/api/ws/workflows/{id}` 连接池、广播 `canvas.patch` / `run.status` / `node.event` | 轻量单测 |

---

## 8. 分阶段实施路线

### Phase 0：全站传输层切换（SSE → WebSocket）
- 实现前端通用 `src/lib/ws/websocket-client.ts`（含单测）。
- 实现后端 `backend/app/routers/ws.py`（`WS /api/ws/events`，复用 `EventBus` 与 `replay_since`）。
- 切换 `StreamProvider` 到 `GlobalEventsWsAdapter`，同步更新 `CLAUDE.md`、`openspec/project.md`、`docs/architecture/02-stream-events.md`。
- 验收：现有 IM 对话、审批、流式渲染、断线重连补发与 `resync` 全量回归通过。

### Phase 1：画布 WebSocket + `WorkflowEngine` MVP
- 按 [Spec 26](./26-conversation-default-workflow-dispatch.md)，绑定工作流的会话默认按编排发送，可在输入框切回普通对话。未绑定会话沿用聊天流程。画布独立启动时创建执行会话承载消息、产物、审批与工作区；选择已有会话时继承其工作区与审批策略。
- 工作流库由 `GET/POST /api/workflows` 和 `DELETE /api/workflows/{id}` 提供。会话绑定通过 `PUT /api/conversations/{id}/workflow` 更新，显式启动通过 `POST /api/workflows/{id}/runs` 进入同一调度器。
- 数据库迁移：新增 `workflows` / `workflow_runs` / `workflow_node_runs`，扩展 `conversations.workflow_id` 与 `provider_sessions.session_scope_key`。
- 实现 `WS /api/ws/workflows/{workflowId}` 与前端 `WorkflowWsAdapter`（`init` + 操作队列 + 乐观锁），替换 `workflow-store.ts` 的 `localStorage` 持久化。
- 实现自研 `WorkflowEngine`（`start` / `agent` / `condition` / `output` + 串并行调度 + 线程隔离 + 幂等键 + 单节点调试 + 重启自愈）。
- 前端画布接入运行/暂停/恢复/停止、节点状态灯、节点实时日志与审批抽屉、对话框绑定工作流入口。
- 验收：在画布中编排本机 Codex + Claude Code + DSH 跑通真实开发流，刷新页面/断线重连后状态完整恢复。

### Phase 2：工程级稳定性（对标 `t3code`）
- 并行编码节点 **Git Worktree 自动隔离** 与回收（`WorktreeCoordinator`）。
- Agent 节点结构化 JSON Schema 校验与原线程自动纠错（最多 2 次）。
- 失败回退分支（`on_error` / Fallback Agent）与节点级耗时/Token 汇总统计。

### Phase 3：高阶编排拓展
- 新增节点类型：`human_gate`（人工审批/多选决策）、`script`（受 Workspace 沙箱约束的本地测试/构建脚本）、`loop`（受最大迭代次数保护的「编码→跑测→修复」闭环）、`sub_workflow`。
- 支持定时（Cron）/ Webhook 触发，以及在 IM 群聊中通过 `/workflow <名称>` 触发编排。

## Bot 与群聊节点

从编排的「选择 Bots」点选现有独立 Bot 或群聊，生成一个 `kind: 'bot'` 节点，保存 `{kind: 'bot', targetKind: 'bot' | 'group', botId}` 与节点任务设置（老节点缺 `targetKind` 时按无歧义规则解析）。拥有多条聊天的同一 Bot 在选择器中仅出现一次；运行使用当前编排工作区，不读取来源私聊的临时模型覆盖。

编排根运行启动时递归遍历可达图与已发布子副本，将各 Bot 节点的身份与记忆可见性冻结至 `workflow_runs.bot_snapshots_json`：本次运行中修改 `SOUL.md` 或改名不影响未执行节点，下一次运行加载新版本；嵌套 Bot 节点切换为被引用者身份，不继承外层 Bot 记忆。节点记忆授权默认关闭，需在检查器按 `(workflowId, nodeId, botId)` 显式开启；复制、发布、导入 JSON、删除节点或切换来源均不继承且自动撤销旧授权。群聊节点仍按成员顺序执行并聚合 `text`、`json.members`、`artifactIds` 和 `usage`；若任一成员归档、缺失或不可用，在首位成员执行前报错。详见 [Bot 独立身份与长期记忆开发文档](../../openspec/changes/add-bot-identity-and-memory/design.md)。
