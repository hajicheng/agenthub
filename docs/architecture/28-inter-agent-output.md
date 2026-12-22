# AgentHub 跨 Agent 输出获取与协作开发文档

> **文档目的**：参考 T3 Code 的跨 Agent 输出获取与协作架构，结合 AgentHub 现有技术栈（FastAPI + SQLite + `EventBus` + `AgentHubLocalMcpServer` + LangGraph + Workflow），制定分阶段落地需求、接口契约、数据模型、安全边界与测试验收标准。
>
> **实施原则**：先落地**只读、受控的按需拉取底座（Phase 1）**，再依次叠加**事件驱动等待（Phase 2）**、**异步并行委派与推式唤醒（Phase 3）**、**结构化输出协议（Phase 4）**。

---

## 1. 背景与核心设计原则

### 1.1 当前痛点（AgentHub 现状）

基于当前代码库现状，AgentHub 已经具备较好的基础设施：
- **本地 MCP 服务与桥接已就绪**：`backend/app/services/provider_mcp.py`（`AgentHubLocalMcpServer`）和 `scripts/provider-bridge/mcp-stdio.mjs` 已能将工具暴露给外部 Provider（Claude Code、Codex、ACP 等）。
- **结构化持久化已就绪**：SQLite 中已有 `conversations`、`agent_runs`、`messages`（`parts` 数组）、`artifacts`、`run_signals`、`run_message_queue`。
- **事件总线与 Workflow 校验已就绪**：`backend/app/services/event_bus.py` 支持带序列号重放订阅；`backend/app/workflow/node_executors.py` 已有 JSON Schema Draft 2020-12 校验与纠错重试。

但跨 Agent 输出获取仍存在以下核心缺口：
1. **MCP 工具缺失**：`provider_mcp.py` 的 `TOOLS` 仅开放了 `write_artifact / read_artifact / deploy_artifact / deploy_workspace / ask_user`，Agent 无法查询或读取其他 Agent Run 或会话的输出。
2. **委派仅支持单任务同步阻塞**：`backend/app/runner/orchestration_graph.py` 中 `delegate_task` 使用 `await child_task` 同步卡住父 Run，无法一次并行派发多个子 Agent，也不支持异步完成唤醒。
3. **并排 Agent 无法协作**：同时运行的多个平级 Agent 或兄弟子 Agent 无法等待彼此完成，也无法按需拉取对方结论。
4. **缺少防上下文爆炸机制**：尚无统一的结果抽取规则与分页/截断/字节预算控制。

### 1.2 核心设计原则（参考 T3 Code）

1. **过程隔离，结果按需拉取**：子 Agent 执行过程中的几十轮工具调用、终端日志、推理过程保留在其自身 Run 中，不自动灌入父 Agent 上下文。
2. **纯代码规则提取，零额外 LLM 成本**：默认结果摘要（`summary`）通过确定性规则提取最终助手回复与关联产物，不额外调用模型做二次总结。
3. **严格上下文预算**：所有读取接口必须施加单条字符截断与整包字节上限（默认 **30 KB**），支持基于游标/偏移量的分段续读。
4. **推拉结合，禁止轮询**：
   - 父子场景：子任务完成由服务端合并唤醒（Push），父 Agent 收到短通知后主动拉取结果（Pull）；
   - 并排场景：通过事件总线阻塞等待（`wait_agent_run`），禁止提示 Agent 死循环轮询。
5. **统一走 ToolRegistry + Local MCP**：所有能力统一注册在 `backend/app/tools/registry.py`，并透出到 `AgentHubLocalMcpServer`，确保内置 Adapter（Custom / Claude）与外部 Provider（Codex / ACP）能力完全一致。

---

## 2. 分阶段实施路线图

| 阶段 | 优先级 | 核心交付 | 解决的问题 | 预估影响面 |
| :--- | :--- | :--- | :--- | :--- |
| **Phase 1（先做）** | **P0** | `list_agent_runs`、`read_agent_output`、`extract_run_summary` + 接入 `provider_mcp.py` | 补齐只读拉取底座；内置/外部 Agent 均可按需安全读取其他 Run 输出 | 新增 1 个 service + 注册 2 个工具（零状态机改动） |
| **Phase 2** | **P1** | `wait_agent_run`（基于 `EventBus` 无竞态等待） | 解决并排 Agent / 兄弟子 Agent 之间“等对方跑完再拿结果” | 复用 `event_bus`，新增 1 个只读工具 |
| **Phase 3** | **P1** | `delegate_task` 支持 `mode: "async"` + `task_status` + `task_cancel` + 服务端合并唤醒 | 支持主 Agent 一次并行派发多个子 Agent，异步收敛唤醒 | 涉及 `orchestration_graph.py`、`agent_runner.py`、DB 新表/字段 |
| **Phase 4** | **P2** | `outputSchema` + `submit_output` MCP 工具 | 跨 Agent 强类型 JSON 交付，降低自由文本解析失败率 | 复用 `workflow/node_executors.py` 校验逻辑，`agent_runs` 增字段 |

---

## 3. Phase 1（P0 · 首要实现）：受控输出发现与读取底座

### 3.1 新增核心服务：`backend/app/services/agent_output_service.py`

将结果提取、视图格式化、截断裁剪、敏感信息脱敏集中在一个无副作用的纯服务模块中，供 `tool_registry`、MCP、Workflow 以及后续 `task_status` 共同复用。

#### A. 纯规则结果提取：`extract_run_summary(run_id: str)`
参考 T3 Code 的 `subagentResultForRun`，提取逻辑如下：
1. 读取 `agent_runs` 记录（`status`、`state`、`error`、`agent_id`、`conversation_id`、`started_at`、`finished_at`）。
2. 读取该 `run_id` 下 `role = 'agent'` 的消息（按 `created_at, rowid` 排序），解析 `parts` JSON。
3. **文本提取规则**：
   - 取最后一个包含非空 `type == "text"` 的消息文本作为主结论；
   - 若 `run.state in ("failed", "aborted", "interrupted")`：返回错误信息，并在其后附加“失败前最后一条非空助手文本”（若存在）；
   - 若 `run.state == "complete"` 且无任何非空文本：
     - 若有 `report_task_result` 工具调用记录，回退读取其 `summary`；
     - 若产出了 `artifact_ref`，生成占位提示（如 `"Run completed and produced N artifact(s): ..."`）；
     - 否则返回 `"Agent run completed without text output."`。
4. **产物关联**：收集该 `run_id` 下所有 `artifact_ref` 中的 `artifactId` 及对应 `title / type / version`（去重）。
5. **结构化输出（预留 Phase 4）**：若 `agent_runs.structured_output_json` 非空，一并附带。

#### B. 敏感信息脱敏：`redact_sensitive_text(text: str)`
在对外返回前对文本执行基础脱敏（与 `observability.py` 脱敏策略对齐）：
- Bearer Token / API Key 形态（如 `sk-...`、`Bearer ...`、环境变量密钥值）替换为 `[REDACTED]`；
- 过滤本地 MCP 临时 Token。

#### C. 预算与安全截断
- **单条默认字符上限**：`DEFAULT_MAX_CHARS_PER_ITEM = 500`（允许调用方在 `100 ~ 20_000` 间指定）。
- **整包字节硬上限**：`READ_OUTPUT_MAX_BYTES = 30_000`（UTF-8 编码字节数，防止外部客户端如 Claude Code 因单次 MCP 返回过大而落盘溢出）。
- **裁剪策略**：
  - 优先保证至少返回 1 条有效记录（不会返回空页）；
  - 当总字节超限时，优先减少当前页条数；若单条即超限，使用二分查找按 UTF-8 字符边界缩减该条文本，并标记 `truncated: true` 与 `nextTextOffset`。

---

### 3.2 工具 1：`list_agent_runs`

用于让 Agent 发现当前会话（或指定会话）中正在运行或已完成的 Agent Run，获取 `runId`、`agentId`、状态与简短预览。

- **工具名称**：`list_agent_runs`
- **`replay_policy`**：`"safe"`（只读、幂等、免人工审批）
- **暴露范围**：加入 `WORKSPACE_TOOL_NAMES` 与 `provider_mcp.py` 的 `TOOLS`

**入参 Schema**：
```json
{
  "type": "object",
  "properties": {
    "conversationId": {
      "type": "string",
      "description": "目标会话 ID；省略时默认为当前会话。"
    },
    "parentRunId": {
      "type": "string",
      "description": "仅筛选指定父 Run 派发出来的子 Run。"
    },
    "agentId": {
      "type": "string",
      "description": "按指定 Agent ID 过滤。"
    },
    "states": {
      "type": "array",
      "items": {
        "type": "string",
        "enum": ["running", "waiting_signal", "paused", "complete", "failed", "aborted", "interrupted"]
      },
      "description": "按运行状态过滤。"
    },
    "limit": {
      "type": "integer",
      "minimum": 1,
      "maximum": 50,
      "default": 10
    },
    "cursor": {
      "type": "string",
      "description": "分页游标（上一页返回的 nextCursor）。"
    }
  },
  "additionalProperties": false
}
```

**出参结构**：
```json
{
  "conversationId": "conv_xxx",
  "runs": [
    {
      "runId": "run_abc",
      "agentId": "agent_coder",
      "agentName": "Coder",
      "parentRunId": "run_parent",
      "state": "complete",
      "startedAt": 1734200000000,
      "finishedAt": 1734200045000,
      "error": null,
      "preview": "已完成登录模块修复，修改了 2 个文件，pytest 全部通过...",
      "artifactIds": ["art_123"],
      "hasStructuredOutput": false
    }
  ],
  "nextCursor": "..."
}
```
> `preview` 硬限制最多 200 字符（单行压缩），仅用于帮助调用方判断是否需要进一步调用 `read_agent_output`。

---

### 3.3 工具 2：`read_agent_output`

对标 T3 Code 的 `t3_thread_read`，支持按 Run 或按会话受控读取输出。

- **工具名称**：`read_agent_output`
- **`replay_policy`**：`"safe"`（只读、幂等、免人工审批）
- **暴露范围**：加入 `WORKSPACE_TOOL_NAMES` 与 `provider_mcp.py` 的 `TOOLS`

**入参 Schema**：
```json
{
  "type": "object",
  "properties": {
    "runId": {
      "type": "string",
      "description": "目标 Agent Run ID。与 conversationId 二选一；若两者都传，以 runId 为准并校验归属。"
    },
    "conversationId": {
      "type": "string",
      "description": "目标会话 ID。仅传 conversationId 时，默认读取该会话的最近消息/活动。"
    },
    "view": {
      "type": "string",
      "enum": ["summary", "messages", "activity"],
      "default": "summary",
      "description": "summary: 仅返回该 Run 最终结论与产物列表（最省上下文）；messages: 返回对话文本消息；activity: 包含工具调用、思考摘要、产物引用等全量过程。"
    },
    "limit": {
      "type": "integer",
      "minimum": 1,
      "maximum": 50,
      "default": 10,
      "description": "messages/activity 视图每页最多返回条数。"
    },
    "beforeCursor": {
      "type": "string",
      "description": "向更早消息翻页（默认最新在前）。"
    },
    "afterCursor": {
      "type": "string",
      "description": "从头或指定位置向后顺序读取；传 \"start\" 表示从最早一条开始。"
    },
    "maxCharsPerItem": {
      "type": "integer",
      "minimum": 100,
      "maximum": 20000,
      "default": 500
    },
    "messageId": {
      "type": "string",
      "description": "单条续读模式：指定被截断的消息 ID。"
    },
    "textOffset": {
      "type": "integer",
      "minimum": 0,
      "default": 0,
      "description": "单条续读模式：从上一页返回的 nextTextOffset 继续读取剩余文本。"
    }
  },
  "additionalProperties": false
}
```

**三视图返回说明**：
1. **`view: "summary"`（默认，推荐）**：
   - 返回 `runId`、`agentId`、`state`、`summary`（截断至 `maxCharsPerItem` 或整包上限，若超长带 `textTruncated` / `nextTextOffset` / `messageId`）、`artifacts`（`id / title / type / version`）、`structuredOutput`（若有）、`error`。
   - **注意**：`summary` 视图默认 `maxCharsPerItem` 可放宽至 `4000`（仍受 30 KB 整包上限保护），保证常规结论一次读完，无需二次续读。
2. **`view: "messages"`**：
   - 仅返回 `role in ("user", "agent")` 的 `text` part 与 `artifact_ref` 引用，过滤掉 `thinking`、`tool_use`、`tool_result`。
3. **`view: "activity"`**：
   - 格式化返回所有 `parts`（`text`、`thinking`、`tool_use` 名称与入参摘要、`tool_result` 摘要、`artifact_ref`、`error`），供排错或深度审查使用。

**截断提示规范**：
当任意条目被截断时，响应中附带：
- 条目级：`textTruncated: true`、`totalChars: number`、`nextTextOffset: number`
- 顶层级：`note: "One or more items were truncated. Call read_agent_output with messageId and textOffset=nextTextOffset to read the remaining text."`

---

### 3.4 访问范围与安全边界（Phase 1）

1. **默认同会话可见**：Agent 读取当前 `ctx.conversation_id` 内的任意 Run 始终允许。
2. **跨会话读取策略**：
   - 第一期默认**允许同本地库内只读跨会话读取**（方便用户在一个会话里让 Agent 参考另一个会话的结果），但禁止读取已删除/不存在的会话；
   - 预留 `allow_cross_conversation_read: bool` 配置开关（挂在 `app_settings` 或对话配置），以便后续多租户/严格隔离模式收紧。
3. **免审批声明**：在 `hitl_approval.py` 中确认 `list_agent_runs` 与 `read_agent_output` 属于只读安全工具，不触发弹窗审批，也不阻塞 Plan/Review 模式。

---

## 4. Phase 2（P1）：事件驱动等待与并排 Agent 协作

### 4.1 工具：`wait_agent_run`

解决**两个并排执行的 Agent** 或 **兄弟子 Agent** 需要“等对方跑完再读取输出”的场景，替代低效的 `sleep` 轮询。

- **工具名称**：`wait_agent_run`
- **`replay_policy`**：`"safe"`
- **暴露范围**：`WORKSPACE_TOOL_NAMES` + `provider_mcp.py` 的 `TOOLS`

**入参 Schema**：
```json
{
  "type": "object",
  "properties": {
    "runId": {
      "type": "string",
      "description": "要等待的目标 Agent Run ID。"
    },
    "timeoutMs": {
      "type": "integer",
      "minimum": 1000,
      "maximum": 45000,
      "default": 30000,
      "description": "单次最大等待毫秒数（上限 45s，防止 MCP HTTP 连接超时）。"
    },
    "untilOutput": {
      "type": "boolean",
      "default": false,
      "description": "Phase 4 扩展：是否额外等待目标 Run 提交 structuredOutput。"
    }
  },
  "required": ["runId"],
  "additionalProperties": false
}
```

### 4.2 无竞态实现要点（关键）

直接复用 `backend/app/services/event_bus.py`，严格遵守“**先订后查**”顺序：
1. 调用 `last_id = event_bus.last_event_id()` 并建立订阅 `event_bus.subscribe_since(last_id)`（或 `subscribe()`）。
2. 查询 SQLite 中 `agent_runs` 的当前 `state`：
   - 若已处于终态（`complete / failed / aborted / interrupted`），立刻取消订阅并返回结果；
   - 若正在等待人类审批（`state == "waiting_signal"`），在返回中附带 `waitingForApproval: true`（若超时可提示调用方）。
3. 否则异步等待队列事件，同时监听 `ctx.abort_event.wait()` 与 `timeoutMs` 超时：
   - 仅过滤 `event.get("type") == "run.state"` 且 `event.get("runId") == target_run_id` 的事件；
   - 一旦进入终态，立刻退出等待；
   - 若 `ctx.abort_event` 触发，立即取消订阅并中止；
   - 若超时，再查一次 SQLite 兜底（防止边界竞态），返回 `timedOut: true` 与当前 `state`。
4. **返回内容**：
   - 进入终态时：直接附带 `summary` 预览（可选调用 `extract_run_summary` 返回截断版）与 `artifactIds`，减少一次多余的 MCP 往返；
   - 超时时：返回 `timedOut: true, state, next: "Target run is still active. Call wait_agent_run again if you still need its result."`。

### 4.3 防死锁保护
- **禁止自等**：若 `runId == ctx.run_id`，立即返回错误 `Cannot wait on current run`。
- **禁止循环等待**：检测等待图（内存维护 `waiting_edges: dict[caller_run_id, target_run_id]`），若 `A -> B -> ... -> A` 成环，直接返回错误 `Circular wait detected`，防止两个并排 Agent 互相死锁。

---

## 5. Phase 3（P1）：异步并行委派、合并唤醒与任务状态

将目前 `orchestration_graph.py` 中的单任务同步阻塞委派升级为 **T3 风格的异步并行委派 + 服务端推式合并唤醒**。

### 5.1 数据库扩展（SQLite 迁移）

在 `backend/app/db/bootstrap.py` 新增 `delegated_tasks` 表（或在 `agent_runs` 上补充字段，建议独立建表更清晰）：

```sql
CREATE TABLE IF NOT EXISTS delegated_tasks (
    id TEXT PRIMARY KEY,                          -- taskId
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    parent_run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
    child_run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
    target_agent_id TEXT NOT NULL REFERENCES agents(id),
    task_prompt TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'async',           -- 'sync' | 'async'
    status TEXT NOT NULL DEFAULT 'running',       -- 'running' | 'complete' | 'failed' | 'cancelled'
    delivery_status TEXT NOT NULL DEFAULT 'pending', -- 'pending' | 'queued' | 'acknowledged' | 'disposed'
    result_summary TEXT,                          -- 终态时由 extract_run_summary 写入
    created_at INTEGER NOT NULL,
    finished_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_delegated_tasks_parent ON delegated_tasks(parent_run_id, delivery_status);
CREATE INDEX IF NOT EXISTS idx_delegated_tasks_child ON delegated_tasks(child_run_id);
```

### 5.2 工具升级与新增

1. **`delegate_task` 升级**（保持向后兼容）：
   - 新增可选参数 `mode: "sync" | "async"`（默认可先保持 `"sync"` 兼容旧测试，后续切换为 `"async"`）与 `timeoutMs`（`mode: "sync"` 时最大阻塞 45s，超时自动降级为异步唤醒）。
   - `mode: "async"` 时：经审批（Review 模式下）通过后立即启动子 Run，写入 `delegated_tasks`，**立即返回 `{ taskId, childRunId, status: "running", next: "Completion will wake this run. Do not poll task_status." }`**。
   - 允许主 Agent 在同一轮中连续调用多次 `delegate_task`，实现真正的多子 Agent 并行执行。

2. **`task_status`（新增）**：
   - 入参：`taskId`（仅允许查询当前 `conversation_id` / 父 Agent 派发的任务）。
   - 若任务仍在运行：返回当前状态与防轮询提示 `next`。
   - 若任务已达终态：返回 `status`、`childRunId`、`summary`、`artifactIds`，并**原子更新 `delivery_status = 'acknowledged'`**（避免重复推送唤醒）。
   - 联动优化：若父 Agent 直接调用 `read_agent_output(runId=child_run_id, view="summary")` 且未截断，同样自动标记 `acknowledged`。

3. **`task_cancel`（新增）**：
   - 入参：`taskId`。
   - 中止 `child_run_id`（调用 `agent_runner.abort(child_run_id)`）及其级联子任务，将 `delivery_status` 置为 `disposed`（若任务已完成则保留其 `result_summary`）。

### 5.3 服务端合并唤醒机制（Push Wake）

在 `agent_runner.py` 子 Run 收尾阶段（`_finalize_run`）接入回调：
1. 若结束的 `run_id` 对应 `delegated_tasks` 中 `delivery_status = 'pending'` 的记录：
   - 计算并落库 `result_summary = extract_run_summary(child_run_id)`；
   - 检查同一 `parent_run_id` 下是否已有尚未派发的合并唤醒消息（`run_message_queue` 中存在同类待派发唤醒项）：
     - 若有：将本次 `taskId` **合并**进同一条唤醒消息中，避免 3 个子 Agent 同时结束触发 3 次重复唤醒；
     - 若无：向 `run_message_queue` 写入一条服务端合成消息（`mode = 'queue'`）：
       > `Delegated task(s) <taskId_1, taskId_2> finished. Call task_status or read_agent_output to inspect their results.`
   - 将相关任务的 `delivery_status` 更新为 `'queued'`。
2. 当父 Run 当前轮结束或空闲时，由 `AgentRunner` 自动消费队列启动新一轮，父 Agent 调 `task_status` 拉取结果继续决策。

### 5.4 系统指令注入（Prompt Guidance）

在 `backend/app/runner/agent_runner.py` 拼装系统提示词时，对拥有编排/读取工具的 Agent 注入简短协作规则：
- 派发异步子任务后，**禁止**通过 `task_status` 或 `bash sleep` 轮询，直接结束本轮等待服务端唤醒；
- 收到其他 Agent 的 `runId` 时，先调用 `read_agent_output(runId, view="summary")`，确有需要再切换 `view="activity"` 或用 `textOffset` 续读；
- 并排协作需要等待其他 Run 时，使用 `wait_agent_run` 而非轮询 `list_agent_runs`。

---

## 6. Phase 4（P2）：结构化输出协议（`outputSchema` + `submit_output`）

### 6.1 数据库扩展
在 `agent_runs` 表增加两列（`bootstrap.py` 增量 `ALTER TABLE` 迁移）：
- `output_schema_json TEXT`：本次 Run 要求遵循的 JSON Schema；
- `structured_output_json TEXT`：通过校验的结构化输出 JSON 字符串。

### 6.2 统一校验与工具 `submit_output`
1. 将 `backend/app/workflow/node_executors.py` 中的 `Draft202012Validator` 校验逻辑抽离到公共模块（如 `backend/app/services/schema_validation.py`）。
2. 新增 MCP 工具 **`submit_output`**（`replay_policy="safe"`，允许只读/Plan 模式调用）：
   - 入参：`{ "output": <any JSON value> }`（序列化后上限 **200 KB**）；
   - 校验逻辑：读取当前 `ctx.run_id` 的 `output_schema_json`（无 Schema 时报错提示当前 Run 未要求结构化输出）；
   - 校验失败：返回精确字段路径与错误原因（最多 2000 字符），允许 Agent 在本轮直接修正并重新调用 `submit_output`；
   - 校验成功：落库 `agent_runs.structured_output_json`，并通过 `event_bus` 发布 `run.output_submitted` 事件。
3. **提示词自动注入**：当启动一个带 `outputSchema` 的 Run（来自 `delegate_task` 或 Workflow）时，`AgentRunner` 自动在用户提示词末尾追加 Schema 说明与调用 `submit_output` 的要求。
4. **与 `wait_agent_run` 联动**：支持 `untilOutput: true`，订阅 `run.output_submitted` 事件并直接返回校验后的 `output`。

---

## 7. 涉及文件与模块改动清单

| 模块路径 | 阶段 | 改动说明 |
| :--- | :--- | :--- |
| `backend/app/services/agent_output_service.py` | Phase 1 | **新建**：`extract_run_summary`、`list_runs`、`read_output`、截断/30KB预算、敏感信息脱敏 |
| `backend/app/tools/registry.py` | Phase 1~4 | 注册 `list_agent_runs`、`read_agent_output`、`wait_agent_run`、`task_status`、`task_cancel`、`submit_output` |
| `backend/app/tools/types.py` | Phase 1~4 | 更新 `WORKSPACE_TOOL_NAMES` |
| `backend/app/services/provider_mcp.py` | Phase 1~4 | 将上述工具加入 `TOOLS` 列表（按权限/角色控制暴露） |
| `backend/app/services/hitl_approval.py` | Phase 1~2 | 确保只读读取/等待工具免审批直通 |
| `backend/app/db/bootstrap.py` | Phase 3~4 | 新增 `delegated_tasks` 表、`agent_runs` 增量字段 |
| `backend/app/runner/orchestration_graph.py` | Phase 3 | `delegate_task` 支持 `sync` / `async` 双模式 |
| `backend/app/runner/agent_runner.py` | Phase 3~4 | 子 Run 终态合并唤醒回调、Prompt 协作规范注入、`outputSchema` 注入 |
| `backend/app/workflow/node_executors.py` | Phase 4 | 复用到公共 JSON Schema 校验服务，支持 `submit_output` |
| `docs/architecture/01-core-entities.md` & `docs/architecture/02` | Phase 3~4 | 同步新增实体字段与 `run.output_submitted` 等事件契约 |

---

## 8. 观测与测试验收标准

### 8.1 可观测性（Observability）
- 所有新增工具自动经过 `tool_registry.execute` 的 `trace_step`，在 `extra_metadata` 中记录：
  - `target_run_id`、`view`、`returned_bytes`、`truncated`（用于监控上下文预算命中率）；
  - `wait_duration_ms`、`timed_out`（用于监控等待耗时与异常）；
  - `coalesced_task_count`（用于监控合并唤醒效果）。

### 8.2 测试清单（Pytest + MCP 集成 + E2E）

**Phase 1 单元测试（`backend/tests/test_agent_output_service.py`）**：
1. `extract_run_summary` 覆盖：正常多轮工具调用后仅取最后一条文本、失败 Run 拼接错误与失败前回复、无文本仅有 Artifact 的兜底、空 Run 兜底。
2. `read_agent_output` 覆盖：
   - `summary / messages / activity` 三视图内容过滤正确性；
   - 单条超长文本按 `maxCharsPerItem` 截断，且通过 `messageId + textOffset` 分段续读后拼接结果与原文 100% 一致（含中文与 Emoji，不拆坏 UTF-8 / 代理对）；
   - 多条消息总大小超过 30 KB 时触发整包裁剪且至少保留 1 条；
   - 敏感 Token / API Key 脱敏生效；
   - `list_agent_runs` 按状态、父 Run、游标分页过滤正确。
3. **MCP 集成测试**：启动 `AgentHubLocalMcpServer`，通过 HTTP JSON-RPC `tools/list` 和 `tools/call` 调用 `list_agent_runs` / `read_agent_output`，验证外部 Provider 可正常拉取且免审批。

**Phase 2 测试**：
1. **无竞态测试**：目标 Run 在订阅后、查库前瞬间完成，`wait_agent_run` 仍能立即返回而非死等到超时；
2. 超时返回 `timedOut: true`；`abort_event` 触发时立即退出；
3. 两个并排 Run 互相 `wait_agent_run` 时触发环路检测并报错拒绝。

**Phase 3 测试**：
1. 主 Agent 同轮并行派发 2 个异步 `delegate_task`，验证两者并发运行且结束后合并为 1 条唤醒消息；
2. 读取 `task_status` 后 `delivery_status` 变为 `acknowledged`，不再重复唤醒；
3. `task_cancel` 正确中止运行中的子 Run 并清理待投递唤醒。

**Phase 4 测试**：
1. `submit_output` 提交不合法 JSON 时返回可读校验错误，修正后再次提交成功落库并触发 `run.output_submitted`；
2. 超过 200 KB 的结构化输出被拒绝。

---

## 9. 下一步执行建议

建议按 **Phase 1 → 单元测试与 MCP 联调 → Phase 2 → Phase 3 → Phase 4** 的节奏推进，每个 Phase 独立合入，保证每次改动都可独立验证、随时可用。
