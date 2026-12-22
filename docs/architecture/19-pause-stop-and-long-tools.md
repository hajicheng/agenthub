# Spec 19 — 暂停 / 稳健中止、续接上下文、耗时工具与全链路 Langfuse 可观测性（参考 Deer-Flow）

> 本规格参考 **Deer-Flow 2.0** 的 Run 取消屏障、检查点保留/回滚、命令作用域进程回收与后台任务抽屉设计，结合 AgentHub 现有 **Spec 18（`DurableRuntime` / 统一 HITL / 实时队列）** 与 **`backend/app/observability.py`（Langfuse / OpenTelemetry）** 底座，在本地单机 SQLite + FastAPI + Next.js 五层架构下**一期完整交付**「暂停/中止、续接上下文、长耗时工具流式日志与后台任务抽屉」全部能力，并与 Langfuse 全链路打通。
>
> **交付方式**：**不分期，一期一步到位完整落地**（含 SQLite 迁移、后端运行时、前端交互、Langfuse 埋点与全量自动化测试）。

---

## 1. 背景与当前痛点

AgentHub 在 Spec 18 中已具备 `DurableRuntime` SQLite 检查点、统一三档 HITL 审批、运行中 Steering/Follow-up 队列、无工具态直接打断（Barge-in）以及 Bash 进程树强杀能力。但对照 Deer-Flow 的生产级体验与全链路可观测要求，当前实现仍存在 6 个明确缺口：

| 编号 | 当前代码现状 | 带来的体验问题 / 排障盲区 |
|---|---|---|
| **G1** | `AgentRunner.abort()` 同步写 DB 并推 `run.end`，同时用 `call_soon(task.cancel)` 异步取消任务；`withdraw` / `regenerate` 靠硬编码 `await asyncio.sleep(0.3)` 等清理（[conversation_service.py](../../backend/app/services/conversation_service.py#L575)） | ① 点停止后立刻发新消息，可能与尚未退出的旧 Bash 进程并发写坏同一文件；② 0.3s 盲等既不保险又拖慢响应 |
| **G2** | `_consume_stream` 按 100ms 节流刷盘 `_message_buffers`，而 `abort()` → `_finalize_run()` 未先把最后 `<100ms` 内存增量刷入 `messages.parts`（[agent_runner.py](../../backend/app/runner/agent_runner.py#L827-L829)） | 点停止瞬间刷新页面，半截回复可能比 SSE 画面少最后几个字；新对话中途停止也未自动补标题 |
| **G3** | `build_history_for()` 跨轮只抽纯文本与悬空工具（[conversation_context.py](../../backend/app/services/conversation_context.py#L58-L78)），丢弃上一轮已完成工具的 `tool_use` / `tool_result` | 跑完 3 个 `fs_read` 后中途点停，用户再打字说「继续」，AI 忘记刚才读过的内容，会重新再读一遍文件 |
| **G4** | `abort` 只能写入终态 `aborted`（不可原地点「继续执行」）；编辑重发/重生成中途点停无回滚机制 | 无法“暂停检查后再原地继续”；编辑重发后悔点停会在记录里留一条残缺回复 |
| **G5** | `_bash_handler` 等命令完全退出后才一次性返回 `stdout/stderr`（[registry.py](../../backend/app/tools/registry.py#L241-L301)）；无后台长任务管理 | 跑 3 分钟测试/构建时前端卡片一片空白干等，点停后已跑日志全丢；5~15 分钟超慢任务或未来 Spec 15 外部 MCP 慢工具会锁死聊天框 |
| **G6** | `observability.py` 中 `trace_step` 在 `abort_event.is_set()` 时会无条件覆写 `status = "aborted"`（[observability.py](../../backend/app/observability.py#L196-L197)），且工具调用/暂停/回滚/后台任务缺乏细粒度埋点 | ① `paused` / `rolled_back` / `backgrounded` 会被误记为 `aborted` 或 `failed`；② 无法在 Langfuse 中区分“工具超时 / 用户急停 / 正常失败 / 转后台”，也无法把脱离主协程的后台任务串联回原 Trace |

---

## 2. 交付范围与非目标（一期完整交付）

### 2.1 一期完整交付清单

1. **稳健中止与收尾屏障（Finalizing Barrier）**：
   - 按会话维护清理屏障 `wait_for_prior_finalizing()`，彻底移除 `conversation_service.py` 中的 `asyncio.sleep(0.3)`；
   - 停止/暂停落盘前强制刷盘 `_message_buffers` 最后 `<100ms` 内存增量；
   - 新对话中途停止/暂停时，自动本地截取首条消息补齐标题（0 延迟、0 LLM 费用）；
   - 前端提供柔和的 `stopping`（「正在停止…」）过渡态。
2. **中止 / 暂停后输入「继续」不失忆**：
   - 紧跟在上一轮刚 `aborted` / `paused` / `interrupted` 后的新 Run，自动继承上一轮 `checkpoint_json` 中已完成的工具调用与结果（走现有悬空修复器与 Token 预算裁剪），不再重读前序文件。
3. **统一控制动作（`abort` / `pause` / `rollback`）**：
   - `POST /api/runs/{run_id}/abort` 扩展可选动作 `action: 'abort' | 'pause' | 'rollback'`（默认 `'abort'` 向后兼容）；
   - `pause` 保留检查点与 `run_steps`，前端展示 `⏸ 运行已暂停 [继续执行] [彻底结束]`，点「继续执行」走 `POST /runs/{run_id}/resume` 原地续跑；
   - `rollback` 在编辑重发 / 重新生成中途取消时原子还原前序消息与产物快照；
   - 群聊子 Run 跟随主 Run 正常联动中止 / 暂停 / 恢复。
4. **耗时命令实时滚动日志 + `CommandScope` 0.1s 急停**：
   - 引入 `CommandScope` 按 `run_id` 登记活跃进程，0.1s 响应急停并强杀整棵进程树（Win `taskkill /T /F` / POSIX `killpg SIGKILL`）；
   - 流式推送 `tool.output.delta`（100ms 节流 + 32KB/256 行滑动窗口 + `.agenthub-data/tool-logs/<call_id>.log` 完整落盘）；
   - 急停后保留已吐出的半截日志写入 `tool_result` 并在前端 Bash 卡片展示耗时与输出。
5. **右上角「后台任务抽屉」（Background Tasks Drawer）**：
   - 新增 `background_tasks` SQLite 表与 `BackgroundTaskService`；
   - 支持长耗时 Bash 命令一键**「转后台运行」**（剥离当前 Run 生命周期，主聊天立刻空闲），同时预留 **Spec 15 外部 MCP 慢工具**的标准 `BackgroundTaskDriver`（`submit` / `poll_status` / `cancel`）；
   - 聊天顶栏增加带活跃数角标的「后台任务」按钮与 shadcn 抽屉 UI，支持独立查看日志与单条取消；新增内置工具 `list_background_tasks` / `cancel_background_task`。
6. **全链路 Langfuse 可观测性**：
   - 升级 `observability.py` 支持非失败控制态（`paused` / `rolled_back` / `backgrounded` / `timed_out`）不误标 `aborted`/`failed`；
   - 为工具调用（流式 Bash、急停、超时、转后台、内置后台管理工具）、Run 控制（暂停切片、恢复、回滚、收尾屏障等待）、上下文工具继承、后台任务全生命周期补齐结构化 Span、Metadata、脱敏与跨协程 Trace 串联。

### 2.2 非目标（明确不照搬 Deer-Flow 的云端复杂度）

- ❌ 不做多 Worker 心跳租约、跨进程取消转发与死节点接管（AgentHub 为本地单机 SQLite 单后端进程）。
- ❌ 不做多角色 RBAC `runs:cancel` 权限体系（本地单用户场景）。
- ❌ 不做 Docker / E2B 远程云沙箱管理（继续使用本地 Workspace 沙箱）。
- ❌ 不做 Deer-Flow 的 `ChildInputGate` 子助手“红绿灯插话冻结”机制（群聊子 Run 跟随主 Run 正常联动即可）。

---

## 3. 架构总览与控制流

严格遵守 `CLAUDE.md §3.1` 五层分层（UI 不直调 SDK，Adapter 不写 DB，工具执行归 L3）：

```mermaid
sequenceDiagram
    actor User as 用户
    participant UI as MessageInput / MessageParts / Drawer (L5)
    participant Store as Zustand + StreamProvider (L4)
    participant API as FastAPI Routers (L3)
    participant Runner as AgentRunner + CommandScope (L3)
    participant Tool as Bash / BackgroundTaskService (L3)
    participant DB as SQLite (L1)
    participant LF as Langfuse / OTel (Observability)

    User->>UI: 点击停止 / 暂停 (或编辑重发中取消)
    UI->>API: POST /api/runs/{runId}/abort { action: abort|pause|rollback }
    API->>Runner: agent_runner.stop(run_id, action)
    Runner->>Runner: 1. 登记 finalizing barrier<br/>2. abort_event.set() + command_scopes.request_cancel(run_id)<br/>3. 广播 run.state(state='stopping')
    Runner-->>Tool: 0.1s 内命中 CommandScope.cancelled<br/>强杀整棵进程树 + 回收已读半截日志
    Tool->>LF: tool.bash 结束 (status=aborted|paused, elapsed_ms, killed_process_tree, output_bytes)
    Tool-->>Runner: 协程退出并回传 partialOutput
    Runner->>DB: 原子收尾事务:<br/>- 强刷 _message_buffers 最后增量<br/>- abort -> aborted / 队列 returned<br/>- pause -> paused / 保留 checkpoint / 队列 paused<br/>- rollback -> 恢复前序消息快照<br/>- 过期 pending run_signals / 补标题
    Runner->>LF: 关闭当前 agenthub.run.phase Span + 打点 run.abort / run.pause / run.rollback
    Runner->>Runner: 递归联动停止运行中的 child runs<br/>释放 finalizing barrier
    Runner->>Store: SSE: run.end / run.state / run.queue.updated / conversation.updated
    Store->>UI: 收口工具卡片(保留半截日志)、回填草稿或展示「继续执行」条
```

---

## 4. 核心模块详细设计

### 4.1 收尾保护屏障、尾缓冲强刷与自动补标题

1. **Finalizing Barrier（参考 Deer-Flow `RunManager.wait_for_prior_finalizing`）**：
   - 在 `AgentRunner` 中维护 `self._finalizing: dict[str, asyncio.Event]`（按 `conversation_id` 索引；空闲时已 `set()`，进入停止收尾时 `clear()`，收尾完成在 `finally` 中 `set()`）。
   - `stop(run_id, action)` 流程：
     1. 检查 DB 中 Run 处于 `running` / `waiting_signal` / `sleeping`；若已终态直接幂等返回；
     2. 在内存记录本次目标控制动作 `self._stop_actions[run_id] = action`（供 `trace_step` 与协程 `finally` 区分 `abort` / `pause` / `rollback`）；
     3. 立即广播 `run.state(state="stopping")`、调用 `abort_event.set()`、`command_scopes.request_cancel(run_id)`、取消 `_timers` 并 `task.cancel()`；
     4. 对无活跃协程的挂起 Run（`waiting_signal` / `sleeping`），直接同步执行终态/暂停落盘；对活跃协程，由协程 `finally`（最长 **3.0s** 硬上限超时保护）完成进程树清理、尾缓冲刷盘与状态落盘后释放屏障。
   - `start_run()` 在进入 `adapter.stream()` 前，以及 `conversation_service.py` 的 `withdraw_latest_user_message` / `regenerate_latest_response` / `edit_and_resend_latest_user_message` 在删除消息前，统一调用 `await agent_runner.wait_for_prior_finalizing(conversation_id, timeout=3.0)`，彻底删除硬编码 `await asyncio.sleep(0.3)`。
2. **`_message_buffers` 尾增量强制落盘**：
   - 在 `_finalize_run()` 与 `_pause_run()` 写数据库前，遍历 `self._message_buffers.get(run_id, {})`，将所有 `status == 'streaming'` 消息的最新内存 `parts` 一次性写入 `messages.parts` 再更新状态，保证刷新页面与中断前 SSE 画面 0 字符偏差。
3. **中断会话自动补标题（参考 Deer-Flow `_ensure_interrupted_title`）**：
   - 当根 Run 因 `aborted` / `paused` 结束时，若 `conversations.title` 仍为默认标题（`'新对话'` / `'New Chat'`），直接从触发消息截取清洗后的前 30 字符更新 `conversations.title` 并发布 `conversation.updated` 事件（0 延迟、0 LLM 费用）。

---

### 4.2 中止 / 暂停后「输入继续」不失忆（Checkpoint 工具上下文继承）

在 `AgentRunner._build_adapter_input()` 组装 `history` 时调用 `build_resumed_tool_context()`：

1. **触发条件**（严格边界，防上下文膨胀）：
   - 非子 Run（`parent_run_id is None`）、非 `isolated`；
   - 查询当前会话在 `trigger_message_id` 之前最近一条顶层 Run（`prev_run`）；
   - 满足：`prev_run.agent_id == agent.id`、`prev_run.state in ('aborted', 'paused', 'interrupted')`、`prev_run.checkpoint_json` 非空、且 `prev_run` 与当前新消息之间无更新的 `context_summary` 或其他已完成的顶层 Run。
2. **合并策略**：
   - 提取 `prev_run.checkpoint_json["messages"]` 中属于 `prev_run` 本轮新增的尾部片段（`assistant(tool_calls) -> tool_result` 序列 + 最终被中止/暂停的半截 `assistant` 文本）；
   - 替换 `build_history_for()` 中对应 `prev_run` 的纯文本气泡；
   - 通过现有 `sanitize_messages_for_provider()` 原位补齐未闭环的悬空 `tool_call`；
   - 受 `max_tokens`（默认 24,000）预算保护：单条超长历史 `tool_result` 超出 4,000 字符做头尾截断并提示可重查；
   - 若上一条 `prev_run` 原为 `paused` 状态，新消息启动并继承上下文后，自动将 `prev_run` 收口为 `aborted`（避免界面残留旧的「继续执行」按钮）。

---

### 4.3 统一控制动作（`abort` / `pause` / `rollback`）

#### 1. 三种动作语义

| 动作 (`action`) | Run 最终状态 (`state`) | `stop_reason` | 检查点 (`checkpoint_json`) | 未消费队列 (`run_message_queue`) | 挂起审批 / 提问 (`run_signals`) | 前端交互 |
|---|---|---|---|---|---|---|
| **`abort`**（默认） | `'aborted'`（终态） | `'aborted'` | 保留供下一轮发消息继承工具上下文 | 标为 `'returned'`，自动退回输入框草稿与附件 | 置为 `'expired'` 并关闭弹窗 | 气泡标「已中止」，按钮恢复就绪 |
| **`pause`**（真暂停） | `'paused'`（`resumable = true`） | `'paused'` | 完整保留当前步检查点与已完成 `run_steps` | 标为 `'paused'`，留在输入框上方队列条 | 置为 `'expired'`，点「继续执行」恢复后重新过审批网关（防止暂停期间文件已变） | 输入框上方显示 `⏸ 运行已暂停 [继续执行] [彻底结束]`；也可直接发新消息携带上下文继续 |
| **`rollback`**（编辑/重生成取消） | `'aborted'`（终态） | `'rolled_back'` | 清空本轮产物/消息 | 标为 `'cancelled'` | 置为 `'expired'` | 原子恢复编辑/重生成前的原消息与原产物，聊天记录回到操作前干净状态 |

#### 2. 子 Run 联动规则

- 主 Run 执行 `abort`：递归 `abort` 所有运行中的子 Run。
- 主 Run 执行 `pause`：递归 `pause` 所有运行中的子 Run；主 Run 点击「继续执行」恢复时，若处于等待子 Run 的 `delegate_task` 步骤，同步恢复对应被暂停的子 Run。

#### 3. `rollback` 快照实现

- `edit_and_resend_latest_user_message` 与 `regenerate_latest_response` 在删除旧消息/旧产物前，将待删除的 `messages` 与 `artifacts` 行打包写入新 Run 的 `agent_runs.rollback_snapshot_json`（仅 `running` 期间有效；Run 正常 `complete` 时清空）。
- 收到 `action='rollback'` 后，在 `finalizing` 结束后的单次 SQLite 事务内：删除本次半途产生的新消息与新产物，原样恢复 `rollback_snapshot_json` 中的原消息与原产物，并发布 `message.removed` + `message.added` 同步前端。

---

### 4.4 耗时命令实时滚动日志 + `CommandScope` 0.1s 急停

参考 Deer-Flow `LocalSandbox` 与 `CommandScope`：

1. **`backend/app/tools/command_scope.py`（新增）**：
   - 按 `run_id` 管理 `CommandScope`（线程安全 `cancelled: threading.Event` + 活跃子进程列表 + `backgrounded_calls: dict[str, asyncio.Event]`）；
   - `command_scopes.request_cancel(run_id)` 由 `AgentRunner.stop()` 第一时间同步置位；新命令启动前调用 `scope.check()` 防止竞态拉起。
2. **`_bash_handler` 流式改造（`backend/app/tools/registry.py`）**：
   - **实时读管道**：Windows 使用 `subprocess.Popen` + `stdout`/`stderr` 双读线程 + 每 **0.1s** 检查 `scope.cancelled` / `background_transfer` / `deadline`；POSIX 使用 `asyncio.create_subprocess_shell(..., start_new_session=True)` 并发读管道并监听 `abort_event` / `background_transfer` / 超时。
   - **滑动窗口 + 完整日志落盘**：内存保留尾部 32KB / 256 行滑动窗口，同时流式追加写入 `.agenthub-data/tool-logs/<call_id>.log`（单文件硬上限 5MB）；每 **100ms** 节流通过 `event_bus.publish` 发出 `tool.output.delta`。
   - **急停保留现场**：命中取消时强杀整棵进程树（Win `taskkill /PID <pid> /T /F` / POSIX `os.killpg(pid, SIGKILL)`），最多 2s 排干尾输出，返回 `ToolResult(ok=False, value={"aborted": True, "action": stop_action, "elapsedMs": ..., "stdout": tail_out, "stderr": tail_err, "logId": call_id, "outputBytes": total_bytes, "truncated": truncated}, error=...)`，前端卡片保留已跑日志与耗时标签。
   - **一键转后台移交**：运行中若收到 `background_transfer` 信号，不再杀进程，而是把进程句柄、读线程、日志文件与当前已读缓冲完整移交给 `BackgroundTaskService`，立即向模型返回 `ToolResult(ok=True, value={"backgrounded": True, "taskId": task_id, ...})`。
3. **前端工具卡片实时展示（`src/components/message-parts.tsx`）**：
   - `app-store.ts` 维护非持久化态 `liveToolOutputByCallId[callId]`，收到 `tool.output.delta` 追加更新，收到对应 `tool.result` 或 `run.end` 清理。
   - Bash 工具卡片运行中自动展开紧凑等宽终端窗（`max-h-48 overflow-auto`，智能自动滚底），底部展示运行计时与「转后台运行」按钮；中止/完成后展示保留的日志与展开完整日志入口。

---

### 4.5 右上角「后台任务抽屉」（Background Tasks Drawer）

参考 Deer-Flow `ThreadBackgroundTasks` 与 `mcp/tasks/` 持久化任务运行时：

1. **统一服务 `backend/app/services/background_task_service.py`（新增）**：
   - 管理两类任务：
     - `kind='bash'`：接管从 `_bash_handler` 一键转后台的本地进程，持续追加日志到 `.agenthub-data/tool-logs/<call_id>.log`，退出时写 `background_tasks` 终态并广播 `background_task.updated`；取消时强杀整棵进程树并更新为 `cancelled`。
     - `kind='mcp'`：预留 `BackgroundTaskDriver` 协议（`submit` / `poll_status` / `cancel`），后续 Spec 15 接入外部 MCP 慢工具时直接复用同一张表、轮询器与取消重试机制。
   - **重启恢复（`background_task_service.recover()`）**：在 FastAPI `lifespan` 启动时与 `agent_runner.recover()` 一并调用：本地 `kind='bash'` 且仍为 `running` 的记录标记为 `failed`（`error="服务重启，本地后台命令已中断"`）；`kind='mcp'` 恢复定时轮询。
   - **优雅停机（`background_task_service.shutdown()`）**：在 `lifespan` 退出时强杀并回收所有本地托管后台进程，避免孤儿进程。
2. **内置工具（`backend/app/tools/registry.py`，`replay_policy='safe'`）**：
   - `list_background_tasks(activeOnly?: boolean)`：返回当前会话活跃/近期后台任务列表与状态摘要；
   - `cancel_background_task(taskId?: string)`：取消指定后台任务（当前仅有 1 个活跃任务时可省略 `taskId`）。
3. **前端抽屉 UI（`src/components/background-tasks-drawer.tsx` + `src/components/chat-panel.tsx`）**：
   - 在 `ChatPanel` 顶部操作栏增加「后台任务」按钮（复用 shadcn `Button` + 活跃任务数 `Badge`，不引入新 UI 库）；
   - 点击打开右侧抽屉（基于项目现有 shadcn `Dialog` 封装侧滑样式或补充 shadcn `Sheet`），分「运行中」与「最近完成」展示耗时、状态、日志预览与单条 `[取消任务]` 按钮。

---

## 5. 全链路 Langfuse 可观测性设计（核心章节）

> 本节严格对齐 `backend/app/observability.py` 与 `docs/architecture/18-runtime-guardrails-and-hitl.md §10` 的契约：所有埋点以 `session_id = conversation_id` 聚合，严格遵守内容脱敏门控与故障隔离红线。

### 5.1 `backend/app/observability.py` 前置升级（必做）

当前 `observability.py`（[observability.py](../../backend/app/observability.py#L188-L197)）存在两处与本 Spec 冲突的硬编码逻辑，必须先升级：

1. **放行非错误控制态，避免被 `fail()` 或 `abort_event` 误覆写**：
   - 定义非异常控制终态集合：`_NON_ERROR_STATES = ("waiting_signal", "sleeping", "paused", "rolled_back", "backgrounded", "timed_out")`。
   - `except Exception`: 仅当 `observation.status not in _NON_ERROR_STATES` 时才调用 `observation.fail(exc)`。
   - `finally`: 仅当 `abort_event is not None and abort_event.is_set() and observation.status not in ("paused", "rolled_back", "backgrounded", "timed_out")` 时，才将 `observation.status` 兜底置为 `"aborted"`。
   - 这样当用户点击「暂停」、触发「编辑回滚」、或把耗时工具「转后台」时，Langfuse 里对应 Span 的状态和 `level` 才会精准反映真实语义，而不是一律显示成 `aborted` 或红色 `ERROR`！
2. **支持 `as_type="tool"` / `"span"` 跨协程接回原 `trace_id`**：
   - 确认 `trace_step(..., trace_context={"trace_id": ...})` 对 `as_type="tool"` 与 `as_type="span"` 同样生效（现代码 `L175-L178` 已支持传入 `trace_context`），确保脱离原协程继续执行的 `background_task.run` 与外部取消 `background_task.cancel` 都能挂回发起该任务的同一条 Trace。
3. **补充日志/流式输出脱敏辅助**：
   - 对 Bash 工具的 `stdout`/`stderr`、`partialOutput` 与后台任务日志预览，统一走 `_content_preview(..., known_secrets)`（自动正则脱敏 API Key / Bearer Token / 私钥 / 密码，50KB 截断，剥离 `cwd` / `absolutePath` 等 `_PRIVATE_FIELDS`）。

### 5.2 Trace 树结构全景（单 `trace_id` 跨暂停与跨后台任务串联）

```text
Trace (trace_id = T1, session_id = conv_xxx)
├── agenthub.run.phase [as_type="agent", phase_index=0, resumed=False]
│   ├── chat.completions / anthropic.messages [as_type="generation", usage=...]
│   ├── tool.fs_read [as_type="tool", status="complete", elapsed_ms=12]
│   ├── tool.bash [as_type="tool", status="backgrounded", elapsed_ms=18400, background_task_id="bgt_01"]
│   │   └── background_task.handoff [as_type="span", task_id="bgt_01", kind="bash", elapsed_before_handoff_ms=18400]
│   └── tool.bash [as_type="tool", status="paused", elapsed_ms=4200, killed_process_tree=True, partial_output_preserved=True]
│   └── run.pause [as_type="span", reason="user_pause", phase="tool", flushed_buffer_messages=1]
│   (▲ 此处正常关闭 phase_index=0 Span，不把用户暂停思考的数分钟/数小时算进执行耗时！)
│
├── background_task.run [as_type="tool", trace_context=T1, task_id="bgt_01", kind="bash", status="cancelled"]
│   └── background_task.cancel [as_type="span", task_id="bgt_01", trigger="ui_drawer", killed_process_tree=True]
│
└── agenthub.run.phase [as_type="agent", trace_context=T1, phase_index=1, resumed=True, resumed_from="paused", pause_duration_ms=45200]
    ├── run.resume [as_type="span", run_id=..., resumed_from="paused", resumed_children_count=0]
    ├── chat.completions [as_type="generation", usage=...]
    └── tool.list_background_tasks [as_type="tool", status="complete", active_count=0]
```

> 若用户未点「继续执行」按钮，而是点停止/暂停后在输入框直接打字说「继续」，新启动的 Run 开启新 Trace（同 `session_id = conv_xxx`），并在 `agenthub.run.phase` 下打出 `context.inherit_tools` Span 关联 `source_run_id` 与 `source_trace_id`，便于在 Langfuse Session 视图中一键追踪前因后果。

### 5.3 全模块 Langfuse 埋点明细表

| 所属模块 | 埋点触发点 | Observation 名称与 `as_type` | `status` 与 `level` | 必带 `metadata`（无内容门控也可安全上报） | `input` / `output`（仅 `LANGFUSE_CAPTURE_CONTENT=true` 上报且强制脱敏） |
|---|---|---|---|---|---|
| **1. 工具调用核心（所有工具）** | `tool_registry.execute()` 执行任意工具（含 `bash`、`fs_read`、`fs_write`、`delegate_task`、`list_background_tasks`、`cancel_background_task`） | `tool.<tool_name>`（`as_type="tool"`） | 成功 `complete`/`DEFAULT`；暂停 `paused`/`DEFAULT`；中止 `aborted`/`WARNING`；转后台 `backgrounded`/`DEFAULT`；超时 `timed_out`/`WARNING`；失败 `failed`/`ERROR` | `run_id`、`call_id`、`step_id`、`replay_policy`、`elapsed_ms`、`is_error` | `input`: 脱敏后工具参数 `args`；`output`: 脱敏后 `result.value` 或 `{"error": ...}` |
| **2. Bash 耗时命令增强** | `_bash_handler` 执行完毕、急停、超时或转后台时写入当前 `tool.bash` 的 `observation.extra_metadata` | 复用当前 `tool.bash`（`as_type="tool"`） | 同上；进程树强杀失败降级时 `level="WARNING"` | `exit_code`、`elapsed_ms`、`output_bytes`、`log_truncated` (bool)、`stream_delta_count`、`command_cancelled` (bool)、`stop_action` (`abort`/`pause`/`rollback`/None)、`killed_process_tree` (bool)、`partial_output_preserved` (bool)、`background_task_id`（若转后台） | 仅开启内容采集时：`input` 为脱敏后命令；`output` 为截断脱敏后的 `stdout`/`stderr` 尾窗（绝不上报 5MB 全量日志文件） |
| **3. 停止 / 暂停 / 回滚控制** | `AgentRunner.stop(run_id, action)` 与 `resume()` | • `run.abort`（`span`）<br/>• `run.pause`（`span`）<br/>• `run.rollback`（`span`）<br/>• `run.resume`（`span`） | `abort` / `pause` / `resume` 为 `DEFAULT`；`rollback` 为 `DEFAULT`（回滚失败 `ERROR`） | `run_id`、`action`、`prev_state`、`phase` (`model`/`tool`)、`aborted_children_count`、`expired_signals_count`、`flushed_buffer_messages`、`auto_titled` (bool)；`pause` 另带 `paused_queue_count`；`resume` 另带 `resumed_from` (`paused`/`interrupted`)、`pause_duration_ms`；`rollback` 另带 `restored_messages_count`、`restored_artifacts_count`、`deleted_messages_count` | 默认不上报任何消息原文；`capture_content=true` 时仅记结构化 ID 列表与摘要 |
| **4. 收尾保护屏障** | `wait_for_prior_finalizing()` **仅在实际发生等待（`waited_ms > 0`）时打点**，无等待不产噪音 | `runtime.finalizing_wait`（`span`） | 正常放行 `complete`/`DEFAULT`；超过 3s 超时强放行 `timed_out`/`WARNING` | `conversation_id`、`trigger` (`start_run`/`withdraw`/`regenerate`/`edit`)、`waited_ms`、`timed_out` (bool)、`blocking_run_ids` | 无 |
| **5. 续接上下文继承** | `build_resumed_tool_context()` **仅在实际继承了前序工具上下文时打点** | `context.inherit_tools`（`span`） | `complete`/`DEFAULT`（若触发截断或悬空修复 `level="WARNING"`） | `run_id`、`source_run_id`、`source_state` (`aborted`/`paused`/`interrupted`)、`source_trace_id`、`inherited_tool_calls`、`inherited_tool_results`、`repaired_dangling_count`、`truncated_results_count`、`estimated_tokens` | 默认不上报内容；开启内容采集时仅记被继承的工具名清单 |
| **6. 后台任务转交与执行** | ① Bash 一键转后台；② 后台任务异步运行全生命周期；③ 取消后台任务（UI 或 AI 工具）；④ 重启恢复后台任务 | • `background_task.handoff`（`span`）<br/>• `background_task.run`（`as_type="tool"`，带 `trace_context` 接回原 Trace）<br/>• `background_task.cancel`（`span`）<br/>• `background_task.recover`（`span`） | 正常完成 `complete`/`DEFAULT`；取消 `cancelled`/`DEFAULT`；重启中断 `failed`/`WARNING` | `task_id`、`kind` (`bash`/`mcp`)、`source_run_id`、`source_call_id`、`elapsed_ms`、`exit_code`、`output_bytes`、`trigger` (`ui_drawer`/`agent_tool`/`shutdown`)、`cancel_retry_count`、`killed_process_tree` (bool) | 开启内容采集时，`background_task.run` 上报脱敏后的命令/工具参数与尾部结果摘要；`cancel` / `recover` 不上报正文 |

### 5.4 安全脱敏与故障隔离红线

1. **内容门控绝不破防**：默认 `LANGFUSE_CAPTURE_CONTENT` 未开启时，所有新增 Span 与 Tool Observation **严禁上报命令原文、stdout/stderr 文本、半截回复内容、用户消息或工具参数**，仅上报状态、耗时、字节数、退出码、数量与 ID。
2. **强制双层脱敏**：开启 `LANGFUSE_CAPTURE_CONTENT=true` 时，命令文本、终端输出尾窗、工具参数与结果必须经 `observability._content_preview(..., known_secrets)` 脱敏（屏蔽环境变量中 `*_KEY/*_TOKEN/*_PASSWORD/*_SECRET`、`stored_trace_secrets()` 及正则匹配的凭证），并强制剥离 `cwd` / `absolutePath` 等隐私字段、截断至 50KB。
3. **绝对故障隔离**：Langfuse 未配置、网络异常、`capture_trace_context()` 或 `span.update()` 抛错时只打 warning 日志，**绝不阻塞或中断**停止、暂停、回滚、进程树强杀、收尾屏障释放与后台任务移交；`lifespan` 停机时照常在 `background_task_service.shutdown()` 与 `agent_runner.shutdown()` 之后调用 `flush_traces()`。

---

## 6. 数据模型、事件与 REST API 契约

### 6.1 SQLite Schema 变更（`backend/app/db/bootstrap.py`）

```sql
-- 1. agent_runs 增量列（经 _safe_alter 幂等迁移）
ALTER TABLE agent_runs ADD COLUMN rollback_snapshot_json TEXT;
ALTER TABLE agent_runs ADD COLUMN paused_at INTEGER;

-- 2. 新增持久化后台任务表
CREATE TABLE IF NOT EXISTS background_tasks (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    source_run_id TEXT,
    source_call_id TEXT,
    kind TEXT NOT NULL,                 -- 'bash' | 'mcp'
    title TEXT NOT NULL,
    command_or_tool TEXT NOT NULL,
    status TEXT NOT NULL,               -- 'running' | 'input_required' | 'completed' | 'failed' | 'cancelled'
    log_path TEXT,
    result_json TEXT,
    error TEXT,
    trace_context_json TEXT,            -- 持久化 Langfuse trace_id，供后台执行/取消接回原 Trace
    cancel_requested_at INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    finished_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_bg_tasks_conv_status
    ON background_tasks(conversation_id, status, created_at DESC);
```

- `agent_runs.state` 允许值：`'running' | 'stopping' | 'paused' | 'waiting_signal' | 'sleeping' | 'complete' | 'aborted' | 'failed' | 'interrupted'`
- `agent_runs.stop_reason` 允许值：`'complete' | 'aborted' | 'paused' | 'rolled_back' | 'failed' | 'interrupted' | 'loop_capped' | 'budget_capped' | 'restart_limit'`

### 6.2 `StreamEvent` 增量（`src/shared/types.ts` & 同步 `docs/architecture/02-stream-events.md`）

```typescript
export type RunState =
  | 'running' | 'stopping' | 'paused' | 'waiting_signal' | 'sleeping'
  | 'resuming' | 'complete' | 'aborted' | 'failed' | 'interrupted'

export type RunStopReason =
  | 'complete' | 'aborted' | 'paused' | 'rolled_back'
  | 'failed' | 'interrupted' | 'loop_capped' | 'budget_capped' | 'restart_limit'

export interface BackgroundTaskRecord {
  id: string
  conversationId: string
  sourceRunId: string | null
  sourceCallId: string | null
  kind: 'bash' | 'mcp'
  title: string
  commandOrTool: string
  status: 'running' | 'input_required' | 'completed' | 'failed' | 'cancelled'
  result: unknown
  error: string | null
  cancelRequestedAt: number | null
  createdAt: number
  updatedAt: number
  finishedAt: number | null
}

// StreamEvent 新增成员（均带 BaseEvent: conversationId, timestamp）
| {
    type: 'tool.output.delta'
    runId: string
    messageId: string
    callId: string
    stream: 'stdout' | 'stderr'
    chunk: string
    elapsedMs: number
    truncated?: boolean
  }
| {
    type: 'conversation.updated'
    title?: string
  }
| {
    type: 'background_task.updated'
    task: BackgroundTaskRecord
  }
```

### 6.3 REST API 清单

```text
# 统一停止 / 暂停 / 回滚接口（向后兼容无 body 调用，默认 action='abort'）
POST   /api/runs/{run_id}/abort
       body (可选): { action?: 'abort' | 'pause' | 'rollback' }
       200: { ok: true, action: 'abort' | 'pause' | 'rollback', state: 'stopping' | 'aborted' | 'paused' }
       404: Run 不存在或已终结（前端对竞态 404/409 按幂等成功处理）

# 恢复暂停的 Run 或暂停的队列（扩展现有接口支持 state='paused'）
POST   /api/conversations/{conv_id}/runs/{run_id}/resume
       200: { ok: true }
       409: 当前会话已有其他活跃 Run 或不可恢复

# 查看长命令完整日志（安全校验 call_id 归属 conv_id）
GET    /api/conversations/{conv_id}/tool-logs/{call_id}
       200: { callId: string, content: string, truncated: boolean, size: number }

# 将运行中的 Bash 工具一键转后台
POST   /api/conversations/{conv_id}/runs/{run_id}/tools/{call_id}/background
       202: { task: BackgroundTaskRecord }

# 后台任务列表 / 单任务日志 / 单任务取消
GET    /api/conversations/{conv_id}/background-tasks
GET    /api/conversations/{conv_id}/background-tasks/{task_id}/log
POST   /api/conversations/{conv_id}/background-tasks/{task_id}/cancel
```

---

## 7. 一期完整代码改动文件清单

| 层 | 文件 | 改动职责 |
|---|---|---|
| L1 DB | `backend/app/db/bootstrap.py`、`backend/app/db/client.py`、`backend/app/config.py` | 新增 `rollback_snapshot_json`、`paused_at` 与 `background_tasks` 表；新增 `get_tool_logs_root()`；`row_to_run` 暴露 `resumable`（含 `state == 'paused'`）与 `canRollback` |
| L3 Obs | `backend/app/observability.py` | 放行 `paused` / `rolled_back` / `backgrounded` / `timed_out` 非错误控制态，避免被 `abort_event` 或 `fail()` 误覆写；保障 `tool` / `background_task` 脱敏与跨协程 `trace_context` 串联 |
| L3 CommandScope | `backend/app/tools/command_scope.py`（新） | 按 `run_id` 管理命令取消标记、活跃进程句柄与转后台移交信号 |
| L3 Tool | `backend/app/tools/registry.py`、`backend/app/tools/types.py` | `_bash_handler` 实时管道读 + 100ms `tool.output.delta` + 日志落盘 + 0.1s 急停保留半截日志 + 一键转后台移交 + 写入 `tool.bash` Langfuse `extra_metadata`；注册 `list_background_tasks` / `cancel_background_task` |
| L3 Background | `backend/app/services/background_task_service.py`（新） | 本地后台进程托管、日志读写、独立取消强杀、`BackgroundTaskDriver` 预留接口、崩溃恢复、停机回收、Langfuse `background_task.*` 跨协程打点 |
| L3 Runner | `backend/app/runner/agent_runner.py`、`backend/app/runner/model_loop.py` | `finalizing` 屏障与 `wait_for_prior_finalizing()`；`stop(run_id, action)` 支持 `abort`/`pause`/`rollback`；尾缓冲强刷；中断自动补标题；`resume()` 支持 `paused` 与子 Run 联动；Langfuse `run.abort`/`pause`/`rollback`/`resume` 与 `runtime.finalizing_wait` 打点 |
| L3 Context & Conv | `backend/app/services/conversation_context.py`、`backend/app/services/conversation_service.py` | `build_resumed_tool_context()` 继承前序中止/暂停 Run 已完成工具上下文并打点 `context.inherit_tools`；撤回/编辑/重生成移除 `sleep(0.3)` 改用 `wait_for_prior_finalizing()` 并写入 `rollback_snapshot_json` |
| L3 Routers & Main | `backend/app/routers/misc.py`、`backend/app/routers/runtime.py`、`backend/app/routers/background_tasks.py`（新）、`backend/app/main.py` | 扩展 `/runs/{run_id}/abort`；新增 `/tool-logs/{call_id}`、`/tools/{call_id}/background` 与 `/background-tasks/*`；`lifespan` 挂载 `background_task_service.recover()` 与 `shutdown()` |
| L4 Shared & Store | `src/shared/types.ts`、`src/db/schema.ts`、`src/lib/api.ts`、`src/stores/app-store.ts` | 同步 `RunState`/`RunStopReason`/`StreamEvent`/`BackgroundTaskRecord`；维护 `liveToolOutputByCallId` 与 `backgroundTasksByConv`；消费新增 SSE 事件与快照同步 |
| L5 UI | `src/components/message-input.tsx`、`src/components/RuntimeControls.tsx`、`src/components/message-parts.tsx`、`src/components/chat-panel.tsx`、`src/components/background-tasks-drawer.tsx`（新） | 「正在停止…」过渡态、暂停/停止交互、`⏸ 运行已暂停 [继续执行] [彻底结束]` 与编辑取消回滚、Bash 卡片实时滚动日志与「转后台运行」按钮、聊天顶栏「后台任务」徽标与抽屉 |
| Docs | `docs/architecture/02-stream-events.md`、`CLAUDE.md` | 同步新增事件协议、工具清单与 Spec 19 索引 |

---

## 8. 安全边界与全量验收测试清单

### 8.1 安全与稳定性红线（对齐 `CLAUDE.md §5`）

1. **硬护栏不可绕过**：所有 Bash 命令（含转后台执行的命令）执行前必须经过 Workspace 沙箱（effective cwd）、双平台黑名单（`security.py`）与关键命令人工审批。
2. **日志访问隔离**：`/tool-logs/{call_id}` 与 `/background-tasks/{task_id}/log` 必须校验归属 `conversation_id` 且禁止路径穿越，单日志文件硬上限 5MB；子进程环境已剥离 `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`。
3. **幂等与超时兜底**：前端对停止竞态返回 `404`/`409` 静默对齐状态不弹报错；`wait_for_prior_finalizing` 带 3.0s 硬超时兜底，绝不永久锁死会话。

### 8.2 实施与验收 Checklist（一期全量覆盖）

#### 实现自检
- [x] 完成 `observability.py` 非错误控制态放行与全部 6 类 Langfuse 埋点
- [x] 完成 SQLite 迁移（`rollback_snapshot_json`、`paused_at`、`background_tasks`）与重启恢复/停机清理
- [x] 完成 `CommandScope`、流式 `_bash_handler`、日志文件管理与一键转后台移交
- [x] 完成 `AgentRunner` `finalizing` 屏障、尾缓冲强刷、自动补标题、`abort`/`pause`/`rollback`、`resume` 与子 Run 联动
- [x] 完成 `conversation_context.py` 前序工具上下文继承与 `conversation_service.py` 回滚快照
- [x] 完成 `BackgroundTaskService`、内置工具 `list_background_tasks`/`cancel_background_task` 与 REST 路由
- [x] 完成前端 Store、Bash 实时日志卡片、暂停/继续/回滚交互与右上角「后台任务」抽屉
- [x] 同步更新 `docs/architecture/02-stream-events.md` 与 `CLAUDE.md`
- [x] 通过 `pnpm typecheck`、`pnpm lint`、`pytest` 与 Playwright E2E

#### 必测自动化用例（Pytest + Playwright E2E）
1. **0.1s 急停与半截日志保留**：持续打印 10 行（每 0.5s 一行）的 Bash 命令在第 3 行时触发停止 → 0.5s 内进程树消失，前端卡片保留前 3 行输出并标「已由用户中止」。
2. **最后 `<100ms` 尾缓冲不丢字**：流式吐字后立刻触发 `abort` / `pause` → DB `messages.parts` 包含最后一个已发 delta，刷新页面文本与中断前一致。
3. **收尾屏障防并发写冲突**：慢清理命令点停后立刻发起新 Run / `withdraw` / `regenerate` → 新操作在旧命令回收完后才执行，且 `runtime.finalizing_wait` 正常记录等待耗时。
4. **中止/暂停后输入「继续」不失忆**：第 1 轮完成 2 次 `fs_read` 后在第 3 步被中止/暂停 → 第 2 轮输入「继续」时，发往模型的 payload 包含前 2 次 `fs_read` 的 `tool_call` 与 `tool_result`，且悬空调用合法修复。
5. **真暂停与原地续跑**：点击暂停 → `state == 'paused'`、队列条展示「继续执行」→ 点「继续执行」从检查点原地恢复，已完成工具不重跑，且 Langfuse 两条 `agenthub.run.phase` 共享同一 `trace_id` 且剥离暂停空等耗时。
6. **编辑重发取消回滚**：编辑历史消息重发中途触发 `action='rollback'` → 消息列表与产物完整还原到编辑前状态。
7. **长命令转后台与独立取消**：Bash 一键转后台后主聊天立刻空闲可发新消息；抽屉可看日志、单条取消仅停该后台进程且不影响主聊天。
8. **Langfuse 专项测试（`test_observability.py`）**：
   - 验证 `tool.bash` 在 `complete` / `aborted` / `paused` / `backgrounded` / `timed_out` 下 status、level 与 metadata 准确；
   - 验证 `paused` / `rolled_back` / `backgrounded` 不会被 `abort_event` 误标为 `aborted` 或 `ERROR`；
   - 验证 `background_task.run` 与 `background_task.cancel` 正确继承并复用原 `trace_id`；
   - 验证 `LANGFUSE_CAPTURE_CONTENT=false` 时不泄露任何命令/日志原文，`true` 时自动脱敏密钥且截断 50KB；
   - 验证 Langfuse 异常/未配置时 100% 故障隔离，不影响任何业务控制流。
