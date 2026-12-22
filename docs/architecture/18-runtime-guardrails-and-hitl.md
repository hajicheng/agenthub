# Spec 18 — 运行时护栏、实时操控、持久化续跑与统一 HITL 审批

> 结合 **Deer-Flow 2.0 业务护栏与风控审批体系** 与 **Pi（`pi-agent-core` / `pi-durable`）运行中操控与持久化状态机语义**，为 AgentHub 构建统一的 L3 运行时控制与容错底座，并与现有 **Langfuse / OpenTelemetry 可观测性体系**（`backend/app/observability.py`）全链路打通：
> 1. **防失控护栏**：循环检测（Loop Detection）+ 悬空 `tool_call` 修复（Dangling Tool-Call Repair）+ 单 Run Token 预算（Token Budget）
> 2. **实时操控队列**：Steering（运行中插话纠偏）+ Follow-up（顺延排队）
> 3. **统一 HITL 审批**：`ask` / `auto`（Auto-LLM 智能风控）/ `full` 三档审批网关，支持编辑参数、精确操作放行与撤销
> 4. **持久化执行与恢复（Durable Runtime）**：每步检查点落 SQLite + Sleep/Signal 挂起唤醒（释放协程、抗重启）+ 崩后按工具幂等策略自动续跑
> 5. **全链路 Langfuse 可观测性**：护栏事件打点、`Auto-LLM` 独立 `generation` 计费、审批等待耗时剥离、以及跨挂起/跨重启的 Trace 连续性
>
> 配套 OpenSpec 变更包见 `openspec/changes/add-runtime-guardrails-and-hitl/`。SQLite 检查点、护栏、队列和审批由 Custom 与 ClaudeCode 的共享 Python 执行循环驱动。§12 记录启用时的策略。

主要实现入口：
- `backend/app/runner/guardrails.py`（循环检测、Token 预算、悬空 `tool_call` 修复）
- `backend/app/runner/model_loop.py`（共享工具循环与 Provider 边界）
- `backend/app/runner/durable_runtime.py`（步骤检查点、Steering/Follow-up 队列、Sleep/Signal 挂起唤醒、重启恢复调度）
- `backend/app/services/hitl_approval.py`（统一审批网关、Auto-LLM 评审、会话级精确放行表）
- 改动：`backend/app/observability.py`、`backend/app/adapters/custom_adapter.py`、`backend/app/adapters/claude_code_adapter.py`、`backend/app/runner/agent_runner.py`、`backend/app/tools/registry.py`、`backend/app/tools/types.py`、`backend/app/services/pending_stores.py`、`backend/app/db/bootstrap.py`

---

## 1. 现状与动机

| 痛点 | 当前代码现状 | 风险 / 局限 |
|---|---|---|
| **无循环检测** | `custom_adapter.py` 硬编码 `MAX_TURNS = 8`，`claude_code_adapter.py` 硬编码 `MAX_TURNS = 10` | 重复报错时照样空转烧 Token；真正需要 15 步的复杂任务又会被提前误杀 |
| **无悬空 `tool_call` 修复** | `conversation_context.py` 跨轮仅抽纯文本；中断/异常不修补工具配对 | 引入工具历史保留、Steering 插话或崩后续跑后，未配对 `tool_call_id` 会触发 Provider HTTP 400 卡死会话 |
| **无事中 Token 预算** | 仅有事后计量与 `usage-dashboard.tsx` 账单统计 | 复杂任务或主 Agent 派发子 Run 时无法事中预警与软着陆封顶 |
| **运行中无法插话或排队** | Run 启动后前端只能等待或彻底 Abort | 发现 Agent 方向跑偏必须整轮作废重来；无法连续下发后续任务排队执行 |
| **HITL 审批碎片化且易失** | `fs_write` / `delegate_task` / `bash` 各自独立，且 `pending_stores.py` 纯内存保存 `asyncio.Future` | 缺统一审批模型与 `Auto-LLM` 智能风控；不支持改参再放行、不支持本会话精确记住；服务重启审批卡与协程全丢 |
| **运行态不抗重启** | `agent_runner.py` 活跃任务全在 `_tasks` 内存字典中 | 后端重启、崩溃或长时间等审批/外部回调时，运行上下文直接丢失，无法从断点续跑 |
| **Langfuse 尚无护栏与跨重启串联** | `observability.py` 的 `Observation` 仅更新固定 `status/error_type`，且依赖进程内 OTel 上下文 | 引入护栏、Auto-LLM 评审与 Signal 挂起重启后，若不改造会导致：费用漏记、审批耗时污染 Run 耗时、唤醒/重启后 Trace 断成两条孤立时间线 |

---

## 2. 两套方案如何有机结合（协同闭环）

本提案并非简单拼接，而是将护栏、操控、审批、持久化与可观测性融合进同一条 L3 运行时主干：

```text
用户输入 / 外部事件 (带 request_id 幂等去重)
   │
   ▼
[运行中操控] Steering 队列 (当前工具批结束后插话) / Follow-up 队列 (本轮结束后顺延)
   │
   ▼
[L3 Durable Runner 状态机 — 每步原子落 SQLite 检查点 + 持久化 Langfuse trace_context]
   ├── 1. 调模型前: 悬空 tool_call 修复 + 注入延迟提醒 (循环/预算警告 + Steering 消息)
   ├── 2. 调模型中: 流式产出 → 持久化本轮 assistant 消息 + 累加 Token 预算 (含子 Run)
   ├── 3. 调模型后: 循环检测 & Token 预算判定 → 达硬上限则剥离 tool_calls 软着陆
   ├── 4. 调工具前: 统一 HITL 审批网关 (Ask / Auto-LLM[独立 generation 计费] / Full + 底线硬护栏)
   │         └─ 需人工审批/提问/外部等待 → 写入 Signal 挂起表, 关闭当前执行 phase span 并释放协程
   │            (服务重启后审批卡仍在; 收到 Signal 后用持久化 trace_context 接回同一 Trace 唤醒续跑)
   └── 5. 进程崩后启动恢复: 扫描未终结 Run
             ├─ waiting_signal / sleeping → 保持挂起等待唤醒
             ├─ 调模型中断 → 计数 restart_count (防崩循环) 后重试或标 interrupted
             └─ 工具执行中断 → replay_policy='safe' 自动重跑; 'unsafe' 写中断结果防重复副作用
```

**关键协同点**：
1. **循环计数与 Token 预算持久化进 Run 检查点**：进程重启续跑后不会把已重复次数和已烧 Token 清零重算。
2. **统一 HITL 审批直接复用 Signal 挂起机制**：审批与 `ask_user` 不再把 Python 协程长期挂在内存里，重启后用户点「批准」仍能精确唤醒原 Run 续跑。
3. **Steering 与悬空修复严格对齐**：插话消息只在整批 `tool_result` 落盘后再注入，永不破坏 `assistant(tool_calls) -> tool_result` 配对。
4. **Phase 切片式 Langfuse Trace**：执行阶段退出挂起时正常结束当前 phase span，唤醒/恢复时通过 `agent_runs.trace_context_json` 接回同一条 `trace_id`，既保证时间线不断裂，又避免等待人类审批数小时把计算耗时拉爆。

---

## 3. 目标与非目标

### 目标

1. 放开 `MAX_TURNS` 硬上限（提升为可配置安全天花板，默认 `24`），由「循环检测 + Token 预算」替代粗暴截断。
2. 每次发往 LLM 的消息序列在序列化前确定性通过悬空 `tool_call` / 孤儿 `tool_result` 修复器。
3. 循环熔断与 Token 预算封顶均采用**软着陆**（剥离未执行 `tool_calls`，强制输出总结），记录结构化 `stopReason`。
4. 支持运行中 **Steering（插话）** 与 **Follow-up（顺延排队）**，提升 IM 群聊与单聊操控感。
5. 建立 **统一 HITL 三档审批（`ask` / `auto` / `full`）**，支持编辑参数放行、会话级精确授权/撤销与 `Auto-LLM` `fail-closed` 风控评审。
6. 建立 **本地 SQLite 级 Durable 检查点 + Sleep/Signal 挂起唤醒 + 崩后安全续跑**（基于工具 `replay_policy` 与 `restart_limit` 防崩循环）。
7. 全链路接入 **Langfuse 可观测性**（护栏打点、`Auto-LLM` 独立 `generation` 计费、跨重启 Trace 串联、严格遵守脱敏与故障隔离）。

### 非目标（首期）

- 不引入外部 Redis / Temporal / K8s 多副本分布式协调（坚持本地单机 SQLite）。
- 不做 LLM 流式中途逐 Token 字节级断点续传（调模型中途崩溃以整次 generation 为单位重试或标中断，已吐出的部分内容保留为 aborted/interrupted 轨迹）。
- 不削弱 `CLAUDE.md §5` 不可绕过的硬护栏（Workspace 路径沙箱与双平台 Bash 黑名单）。

---

## 4. 子模块一：循环检测（Loop Detection）

- **作用域**：按 `(conversation_id, run_id)` 隔离（子 Run 独立窗口），滑动窗口大小 `window_size = 20`，状态随检查点持久化（重启不重置）。
- **结果感知指纹**：`sha256(canonical_json({ tool_name, normalized_args, outcome_class, result_fingerprint }))`。
  - 只有「相同参数 + 相同结果指纹（或连续相同失败）」才累计重复；若同一 `fs_read` 因文件被改动而返回新内容，不计为无效循环。
- **两级响应（延迟注入）**：
  - `warn_threshold = 3`（软提醒）：排队一条提醒，**在下一次调模型构造 messages 时**（所有 `tool` 结果之后）注入，绝不插在 `assistant(tool_calls)` 与 `tool_result` 之间。
  - `hard_limit = 5`（硬熔断软着陆）：剥离当前响应未执行的 `tool_calls`，强制模型用已有信息给出最终回复；记录 `agent_runs.stop_reason = 'loop_capped'` 并发出 `run.guardrail` 事件。

---

## 5. 子模块二：悬空 `tool_call` 修复（Dangling Tool-Call Repair）

在每次调用 LLM API 前的 `sanitize_messages_for_provider(messages)` 中确定性执行（不篡改数据库里的原始 UI 展示记录）：

1. **ID 规范化**：将空白/`None` 的畸形 `tool_call_id` 重写为位置稳定的合成 ID（`synth_tc_<msgIdx>_<pos>`），并同步对齐其相邻结果。
2. **悬空调用原位补齐**：凡 `assistant(tool_calls)` 后缺少对应 `tool_call_id` 结果（如 Abort、超时、进程崩后恢复、`unsafe` 工具被中断），紧跟该 `assistant` 消息**原位插入**合成报错 `tool` 消息：`{"error": "Tool execution was interrupted before returning a result."}`。
3. **孤儿结果清理**：丢弃前置 `assistant` 已不在窗口内的孤儿 `tool` 消息（如压缩/截断边界残留）。
4. **压缩切分约束**：上下文压缩切分点禁止落在 `tool` 结果消息上，必须与对应 `assistant(tool_calls)` 成对保留或归入摘要。

---

## 6. 子模块三：Token 预算（Token Budget）

- **计量范围**：以根 `AgentRun` 为单位，累计根 Run 与其通过 `delegate_task` 派发的所有子 Run 的 Provider 实报 `inputTokens + outputTokens`（复用现有 usage 解析，不重复计缓存命中）；累计值随检查点持久化，重启续跑不归零。
- **与辅助模型调用的账目边界**：`Auto-LLM` 风控评审与会话压缩属于系统辅助调用，**独立记录 Langfuse `generation` 计费**，默认不计入主 Run 的对话步数/Token 预算（在 Langfuse Metadata 中明确标注 `budget_excluded: true` 便于对账）。
- **配置层级**：`app_settings.guardrails_config` 全局默认（默认建议 `250_000` 或 `null` 关闭），可被 `conversations.run_token_budget` 覆盖。
- **两级动作**：
  - `warn_ratio = 0.80`（预算预警）：下次模型请求前延迟注入一次收尾提醒。
  - `hard_ratio = 1.00`（预算封顶软着陆）：剥离后续未执行 `tool_calls`，禁止新派发子 Run，允许模型输出最终总结，记录 `agent_runs.stop_reason = 'budget_capped'`。

---

## 7. 子模块四：Steering（运行中插话）与 Follow-up 队列

参考 `pi-agent-core` 与 `pi-durable` 的队列模型，并适配 AgentHub 的 IM 会话体验：

### 7.1 按运行阶段分流的前端交互（直接打断 vs Deer-Flow 队列切换）

当会话已有活跃 Run 正在执行时，用户发出的新消息不再被禁用，前端与服务端**按当前是否存在进行中的工具副作用**自动分流，避免纯聊天时被迫排队、也避免工具执行中途被误杀：

| 当前 Run 阶段 | 前端输入栏形态 | 用户直接发送的默认行为 | 说明与兜底 |
|---|---|---|---|
| **无工具执行中**（纯聊天、模型正在思考或流式回答，无未结算工具且未挂起） | **不显示模式切换器**；输入框 placeholder 提示「输入可直接打断当前回复」 | **直接打断并发送（Barge-in / Interrupt）** | 立即中止当前流式生成，**保留已输出的半截回复**（标为 `aborted`），紧接着落库用户新消息并立刻开始新回复；若前置轮次有已完成工具结果则保留在上下文中 |
| **有工具正在执行 / 挂起等待**（`bash`/`fs_write`/`delegate_task` 等工具执行中，或处于 `waiting_signal` / `sleeping` 审批/提问/子任务等待态） | 显示 **Deer-Flow 风格 shadcn `DropdownMenu`**（无边框 ghost 按钮 + 下拉箭头，**禁止原生 `<select>`**） | **默认「排队执行」（`follow_up`）**，可切为 **「调整当前任务」（`steer`）** | 绝不自动强杀执行中的工具（需强停时由用户显式点击红色中止按钮）；切换会话时默认模式自动重置为 `follow_up` |

- **Deer-Flow 风格下拉菜单规范（仅工具执行 / 挂起态显示）**：
  - 每个选项采用**标题 + 灰色副标题说明 + 右侧 `✓` 勾选图标**：
    - **排队执行** — *当前任务结束后再执行*（默认，对应 `follow_up`）
    - **调整当前任务** — *在当前工具批次结束后插话纠偏*（对应 `steer`）
- **服务端原子仲裁（防竞态误杀）**：前端判定处于「无工具执行中」并发起打断请求时，服务端在锁/事务内复核 Run 的实时执行阶段；若请求到达瞬间 Run 已切入工具执行或挂起态，服务端**拒绝强杀工具**，自动安全降级为 `follow_up` 入队并通知前端刷新队列条。

| 队列 / 控制动作 | 触发时机 | 适用场景 |
|---|---|---|
| **Interrupt（直接打断并发送）** | 仅当无工具执行时立即中止当前模型流式响应并开新轮 | 纯聊天思考或长篇回答中途换话题、催促继续、补充遗漏 |
| **Follow-up（排队执行，工具态默认）** | 当前 Run 自然完成（无更多工具调用且无 Steering）后，自动开启下一轮 / 续跑 | 连续布置多项后续工作（「改完帮我跑测试并生成报告」） |
| **Steering（调整当前任务）** | 当前工具调用批次全部执行完毕后、**下一次调 LLM 之前**立刻注入消息列表 | 工具运行中发现方向跑偏、补充约束（「别改 A，改 B」「只看 backend 目录」） |

### 7.2 消费、异常与中止语义

- **消费策略**：默认 `one_at_a_time`（逐条消费，每条作为独立用户消息落库并进入上下文），可选 `all`（合并当前队列一次性注入）。
- **幂等准入**：提交接口接受可选 `requestId`，相同 `requestId` 重试直接返回原入队记录，防止网络抖动重复触发。
- **失败 / 熔断后策略（`after_failed_run`）**：当当前 Run 因 `failed`、`loop_capped`、`budget_capped` 或 `interrupted` 结束时，默认**保留**未消费的 Follow-up 队列处于 `paused` 状态并通知用户，用户可一键「继续执行」或「撤销退回输入框」。
- **用户主动 Abort**：立即中止当前 Run，同时把未消费的 Steering/Follow-up 项标记为 `returned` 并回填到前端输入框草稿，不丢用户输入。
- **队列可视化**：前端在输入框上方展示待消费队列条（标注 `插话` / `排队` 标签），支持随时编辑、拖拽调序或取消删除。

---

## 8. 子模块五：统一 HITL 审批（Ask / Auto-LLM / Full）

### 8.1 不可绕过底线 & 纳入范围

- **底线硬护栏（含 `full` 模式亦强制生效）**：
  1. Workspace 路径沙箱（`assert_path_within_workspace`）
  2. 双平台 Bash 黑名单（`find_banned_pattern`，详见 Spec 11）
  3. 外部 MCP 必须显式登记且被当前 Agent 勾选（详见 Spec 15）
- **工具风险分层**：
  - **只读安全（Safe Read）**：`fs_list`、`fs_read`、`read_artifact`、`read_attachment`、`glob`、`grep`、`report_task_result` → 默认直接放行。
  - **受控副作用（Controlled Mutate）**：`fs_write`、`fs_edit`、`bash`、`deploy_artifact`、`deploy_workspace`、`delegate_task`、外部 MCP 工具（`trust='ask'`）→ 统一经过 `HitlApprovalService`。

### 8.2 三档模式语义

由 `conversations.approval_mode`（`'ask' | 'auto' | 'full'`）控制：

1. **`ask`（默认，对应原 `review`）**：
   - 未命中会话级精确放行规则时，创建持久化的 `tool_approvals` 记录并通过 **Signal 机制挂起当前工具步骤**。
   - 用户可选：**批准（Approve）** / **编辑参数并批准（Edit & Approve，修改后必须重新过路径与黑名单底线校验）** / **批准并本会话精确记住（Approve & Remember）** / **拒绝（Reject，可选填写原因反馈给模型）**。
2. **`auto`（Auto-LLM 智能风控）**：
   - 先调用**无工具权限（`tools=[]`）的轻量评审模型**，输入：`用户最新意图摘要 + 工具名 + 规范化参数 + workspace 模式`。
   - 评审模型必须输出严格 JSON：`{ "decision": "allow" | "ask" | "deny", "risk": "low" | "medium" | "high", "reason": "..." }`。
   - 仅当 `decision == "allow"` 且 `risk == "low"` 时自动放行；
   - **`fail-closed` 原则**：评审模型未配置、超时（> 8s）、输出畸形、或判为 `ask` / 中高风险 → **自动回退到 `ask` 弹窗请人审批**；判为 `deny` 则附带高风险告警交人裁决。
   - 评审调用独立记入 Langfuse（`name="hitl.auto_review"`, `as_type="generation"`），不污染聊天正文。
3. **`full`（完全放行）**：
   - 跳过一般受控工具的逐项评审，继续执行底线硬护栏。UI 显式提示高权限态。

**关键 Bash 命令**（依赖变更、文件删除或重置、宿主服务状态等）在三档都需要当次人工批准。精确授权与 Auto-LLM 的低风险结论均不替代这次批准。

### 8.3 精确操作放行与无人值守规则

- **放行粒度**：`per-conversation + tool_name + canonical_scope_key`。文件写入按工作区及精确相对路径，Bash 按工作区及精确命令文本。命令文本包含其参数，单次执行的 `timeoutMs` 独立于授权作用域。会话设置「工具权限」可单条撤销或一键清空。外部 MCP 的作用域约定见 Spec 15。
- **无人值守 Run（预留给定时任务 / 外部回调）**：不可无限挂起等待人工——命中 `ask` 时直接返回结构化 `blocked_requires_approval` 结果。

### 8.4 前端组件与交互一致性约束（对齐 AgentHub shadcn/ui 与 Deer-Flow）

- **禁止裸原生表单控件**：审批模式切换、工具运行中发送方式菜单、记住授权勾选、设置页「运行护栏」枚举与开关，**一律复用项目 `src/components/ui/` 的 shadcn/ui 组件**（`DropdownMenu`、`Button`、`Dialog`、`Badge`、`Tabs` 等，或按需补充统一封装的 `Select` / `Switch` / `Checkbox`），禁止直接使用未样式化的浏览器原生 `<select>` 与 `<input type="checkbox">`。
- **审批模式切换（对齐 Deer-Flow `ToolApprovalMode`）**：使用紧凑的 shadcn `DropdownMenu`（带盾牌图标的 ghost 按钮触发，菜单宽度 `w-80`），每档展示**中文标题 + 一行风险说明 + `✓` 勾选态**（`完全访问 / Full` 使用 `text-destructive` 警示色），底部通过分隔线直接内嵌「撤销本会话授权」入口（预算配置与明细管理保留在「工具权限」弹窗中）。
- **统一审批卡与委派修订**：待审批项内嵌展示在消息区底部（参考 Deer-Flow `ToolApprovalCard`），支持快速批准/拒绝与「详情与编辑」弹窗（编辑批准后必须同步更新已展示的 `tool_use` 参数及后续模型上下文）；当待审批工具为 `delegate_task` 时，保留 Spec 17 的修改意见链路，提交 `revise` 时同步持久化并广播用户反馈消息。

---

## 9. 子模块六：Durable 检查点、Sleep/Signal 挂起与崩后自动续跑

参考 `pi-durable` 的持久化状态机设计，做面向 AgentHub 本地 SQLite 的轻量落地：

### 9.1 每步检查点（Step Checkpointing）

每次 `AgentRun` 的执行被拆分为可落盘的离散阶段，**先原子提交 SQLite，再推 SSE 与执行副作用**：

| Run / Step 状态 | 含义 | 重启后的处理 |
|---|---|---|
| `running`（`model_turn`） | 正在调用 LLM 流式输出 | `restart_count < restart_limit`（默认 3）→ 记一次失败尝试并按退避重新发起本轮；超限 → 标 `interrupted` |
| `running`（`tool_exec`） | 正在执行某个工具调用 | 查工具 `replay_policy`：`safe` 自动重跑；`unsafe` 写入 `interrupted` 工具结果并继续下一模型轮让模型/用户决定 |
| `waiting_signal` | 正在等待外部信号（HITL 审批、`ask_user` 回答、委派子 Run 完成、外部回调） | **保持挂起态**，不占协程；恢复前端待审批卡片，信号到达后立即唤醒续跑 |
| `sleeping` | 定时休眠（退避重试、定时等待 `wake_at`） | 启动恢复调度器按 `wake_at` 重装定时器，到点自动唤醒续跑 |
| `complete` / `aborted` / `failed` / `interrupted` | 终态 | 不再调度 |

### 9.2 工具幂等契约（`replay_policy`）

在 `ToolDefinition`（`backend/app/tools/types.py`）增加声明：

- `replay_policy = "safe"`：纯只读或严格幂等工具（`fs_read`、`fs_list`、`glob`、`grep`、`read_artifact`、`read_attachment`、`report_task_result`）。进程在执行途中崩溃，重启后允许自动重跑（受 `restart_limit` 限制）。
- `replay_policy = "unsafe"`（默认保守值）：有写盘、进程或外部副作用的工具（`fs_write`、`fs_edit`、`bash`、`write_artifact`、`deploy_*`、`delegate_task`、外部 MCP）。进程执行途中崩溃，重启后**绝不自动重跑**，而是提交一条 `interrupted` 错误结果，避免重复副作用。

### 9.3 Sleep / Signal 挂起唤醒原语

- **Signal 定义**：`(run_id, step_id, signal_kind, signal_key, payload_json, expires_at)`，覆盖 `tool_approval`、`ask_user`、`child_run_settled`、`external_callback`。
- **早到信号（Early Signal）与幂等投递**：同一 `(run_id, signal_key)` 重复投递返回 `duplicate`；若信号在任务写完挂起态前到达，先落库保存，挂起时发现已存在则立即唤醒。
- **崩溃循环熔断（`restart_limit`）**：每个 Run 与 Step 记录 `restart_count`，每次重启恢复 `+1`，推进到下一检查点即清零；连续达到 `restart_limit`（默认 `3`）终止并标 `stop_reason = 'restart_limit'`。

### 9.4 多 Adapter 一致性说明

- 当前 FastAPI 后端的 `CustomAgentAdapter`（OpenAI 兼容 SDK）与 `ClaudeCodeAdapter`（纯 Python Anthropic SDK，见 `backend/app/adapters/claude_code_adapter.py`）**均由 AgentHub 自主驱动工具循环并统一调用 `tool_registry.execute(...)`**。
- 因此两者可**同等完整享有**循环检测、悬空修复、Token 预算、Steering/Follow-up 队列、统一 HITL 审批以及步骤级 Durable 检查点续跑（抽取共享 L3 执行循环/护栏助手，避免在两个 Adapter 里重复维护两套逻辑）。
- 未来若恢复外部闭源 CLI/SDK 类型的 `CodexAdapter`，其内部私有循环按该 SDK 暴露的 hook 能力降级接入。

---

## 10. Langfuse 可观测性全链路设计（Observability）

AgentHub 已通过 `backend/app/observability.py` 接入 Langfuse（OpenTelemetry 导出 + `LANGFUSE_CAPTURE_CONTENT` 脱敏开关 + `session_id=conversation_id`）。落地本 Spec 时，若不补齐对应的 Langfuse 埋点与上下文传递，会出现 **Auto-LLM 费用黑洞、审批挂起拉爆耗时、崩后/唤醒后 Trace 断成两截、护栏熔断原因不可见** 四个典型问题。

### 10.1 `backend/app/observability.py` 基础设施升级（前置改造）

1. **`Observation` 支持结构化附加元数据与级别**：
   - 现有 `Observation` 在 `finally` 仅写入 `{"status": ..., "error_type": ...}`；扩展 `extra_metadata: dict[str, Any]` 与 `level: Literal["DEBUG", "DEFAULT", "WARNING", "ERROR"] | None`，使调用方可以在执行过程中动态附加 `stop_reason`、`repeat_count`、`budget_ratio`、`approval_mode`、`resumed` 等结构化属性，且 `finally` 做**合并更新**而非覆盖初始 `metadata`。
2. **补充 `anthropic_usage(...)` 规范化函数**：
   - 与现有 `openai_usage(...)` 并列，确保 `ClaudeCodeAdapter` 和选用 Anthropic 模型的 `Auto-LLM` 评审都能向 Langfuse 上报无重复计算的 `input / output / cache_read / cache_creation` token 计数。
3. **跨挂起 / 跨重启的 Trace 上下文持久化（`trace_context`）**：
   - 提供 `capture_trace_context() -> dict[str, str] | None` 与 `trace_step(..., trace_context=...)` 参数（利用 Langfuse `trace_context={"trace_id": ..., "parent_span_id": ...}` 或 OTel W3C `traceparent`）。
   - Run 首次启动时把生成的 `trace_id` 写入 `agent_runs.trace_context_json`；
   - 当 Run 进入 `waiting_signal` / `sleeping` 释放协程时，**正常关闭当前执行阶段 Span（`agenthub.run.phase`）**，不再让 Span 在等人类审批期间空挂数小时；
   - 当 Signal 唤醒或服务重启恢复时，读取 `agent_runs.trace_context_json`，在**同一条 `trace_id` 与同一 `session_id`** 下开启新的 `agenthub.run.phase`（标注 `resumed=True, phase_index=N, restart_count=K`）。
4. **生命周期 Flush 保障**：确认 FastAPI shutdown lifespan 调用 `flush_traces()`，减少正常停机时的尾迹丢失。

### 10.2 六大子模块 Langfuse 埋点清单

| 子模块 | 埋点触发条件 | Observation 名称与类型 | 必带 Metadata / Usage / Level | 排障与分析价值 |
|---|---|---|---|---|
| **1. 循环检测** | 仅在触发 `warn` 或 `hard_stop` 时打点（正常无循环不产生噪音） | Span：`guardrail.loop_detect`；并更新当前 Run/Phase `extra_metadata` | `action` (`warn`/`hard_stop`)、`tool_name`、`fingerprint`（SHA-256，**不记原参数**）、`repeat_count`、`window_size`、`level="WARNING"`；硬熔断记 `stop_reason="loop_capped"` | 定位最容易死循环的模型/提示词/工具，量化防空转省下的轮次 |
| **2. 悬空 `tool_call` 修复** | 仅在实际发生修补/丢弃/ID 重写时打点 | Span：`guardrail.dangling_repair` | `repaired_dangling_count`、`dropped_orphan_count`、`relabeled_id_count`、`level="WARNING"` | 识别哪个 Provider 吐畸形 ID，或哪条中止/压缩分支产生了损坏配对 |
| **3. Token 预算** | 达到 `warn_ratio`（80%）或 `hard_ratio`（100%）时打点 | Span：`guardrail.token_budget`；更新根 Run/Phase `extra_metadata` | `action` (`warn`/`hard_stop`)、`budget_limit`、`used_input`、`used_output`、`used_total`、`ratio`、`child_run_tokens`、`level="WARNING"`；封顶记 `stop_reason="budget_capped"` | 追查单次任务为何触顶、主 Run 与子 Run 各自占比 |
| **4. 实时操控（直接打断 + Steering / Follow-up 队列）** | 无工具态直接打断重说、Steering 注入、Follow-up 启新 Run、失败暂停队列、Abort 退回草稿 | Span：`queue.barge_in` / `queue.steer_inject` / `queue.paused` / `queue.returned`；打断后及 Follow-up 启的新 Run 独立成 Trace（同 `session_id`） | `queue_item_id`、`mode` (`interrupt`/`steer`/`follow_up`)、`downgraded_to_queue` (bool，打断撞上工具执行时降级标记)、`consumed_count`、`request_id`、`parent_queue_run_id` | 还原模型被直接打断或中途插话的原因、排查排队任务为何暂停 |
| **5. 统一 HITL 审批** | ① 每次受控工具过审批门；② `auto` 模式调评审模型；③ 人工裁决返回 | • Span：`hitl.approval`（与实际执行 `tool.<name>` 分离，不污染 `generation` 耗时）<br/>• **Generation**：`hitl.auto_review`（`as_type="generation"`）<br/>• Span：`hitl.human_decision`（记录等待耗时 `wait_ms`） | • `hitl.approval`：`approval_mode`、`tool_name`、`outcome` (`allow_safe`/`allow_grant`/`allow_auto`/`allow_full`/`approved`/`approved_edited`/`rejected`/`blocked_baseline`/`expired`)、`grant_id`、`args_edited` (bool)<br/>• `hitl.auto_review`：`model`、`provider`、`usage`（**计入 Langfuse 费用报表**）、`decision`、`risk`、`fallback_to_ask` (bool)、`timed_out` (bool)、`budget_excluded=True`（降级时 `level="WARNING"`）<br/>• `hitl.human_decision`：`decision`、`wait_ms`、`args_edited`、`remember_scope` | ① **杜绝 Auto-LLM 费用黑洞**；② 量化评审延迟、误拦率与 `fail-closed` 降级率；③ 剥离人工审批耗时与模型/工具真实耗时 |
| **6. Durable 检查点 / Sleep & Signal / 崩后续跑** | 进入挂起、投递 Signal、启动扫描恢复、步骤重放、触发 `restart_limit` | • Agent/Span：`agenthub.run.phase`（共享持久化 `trace_id`）<br/>• Span：`durable.suspend` / `durable.signal_deliver` / `durable.recover` / `durable.step_replay` | `phase_index`、`resumed` (bool)、`restart_count`、`signal_kind`、`signal_key`、`deliver_status` (`delivered`/`duplicate`/`expired`)、`wake_at`、`replay_policy` (`safe`/`unsafe`)、`replay_action` (`rerun`/`mark_interrupted`)；触发 `restart_limit` 时 `level="ERROR"` | 跨审批/跨重启保持单一 Trace 完整视角，监控崩溃恢复成功率与 `unsafe` 中断频次 |

### 10.3 安全脱敏与隔离红线（对齐现有 `llm-observability` 契约）

1. **内容门控不破防**：默认 `LANGFUSE_CAPTURE_CONTENT` 关闭时，所有新增埋点**只上报计数、状态、枚举、ID 与哈希**，绝不上报用户插话文本、工具参数、编辑后参数或 Auto-LLM 评审原文。
2. **强制密钥脱敏**：开启 `LANGFUSE_CAPTURE_CONTENT=true` 时，`queue.steer_inject` 文本、`hitl.auto_review` 输入输出、`hitl.human_decision` 的 `editedArgs` 必须统一经 `observability._content_preview(..., secrets=...)` 脱敏并做 50KB 截断，禁止明文 API Key / Cookie / Bearer Token 泄漏到 Langfuse。
3. **异常与故障绝对隔离**：Langfuse SDK 未配置、网络不可达或 `capture_trace_context()` 抛错时，只记录 warning 日志，**绝不影响护栏判定、审批放行、Signal 唤醒、检查点落盘或本地 usage 统计**；不向 OTel Span 透传原始 Provider 错误体。

---

## 11. 数据模型、事件与 API

### 11.1 SQLite 变更

- **`conversations` 表**：
  - `approval_mode TEXT NOT NULL DEFAULT 'ask'`（`'ask' | 'auto' | 'full'`；迁移旧 `fs_write_approval_mode`：`'review' -> 'ask'`，旧 `'auto' -> 'full'`）
  - `run_token_budget INTEGER`（可空，覆盖全局默认）
- **`agent_runs` 表**：
  - `state TEXT NOT NULL DEFAULT 'running'`（`'running' | 'waiting_signal' | 'sleeping' | 'complete' | 'aborted' | 'failed' | 'interrupted'`）
  - `stop_reason TEXT`（`'complete' | 'aborted' | 'failed' | 'loop_capped' | 'budget_capped' | 'interrupted' | 'restart_limit'`）
  - `request_id TEXT`（唯一幂等键，同会话防重复提交）
  - `checkpoint_json TEXT`（保存当前步号、循环检测窗口快照、累计 Token 预算、待注入提醒）
  - `trace_context_json TEXT`（持久化 Langfuse/OTel `trace_id` 与阶段计数 `phase_index`，支撑跨挂起/跨重启 Trace 串联）
  - `restart_count INTEGER NOT NULL DEFAULT 0`
  - `wake_at INTEGER`（可空，睡眠唤醒时间戳 ms）
- **`app_settings` 表**：
  - `guardrails_config TEXT`（JSON：循环阈值、默认 Token 预算、Auto-LLM 评审模型、重启上限）
- **新表 `run_steps`**：记录每次 `model_turn` / `tool_exec` 的意图、状态、`replay_policy`、`tool_call_id`、结果摘要与 `restart_count`。
- **新表 `run_signals`**：持久化挂起与已投递信号（`id, run_id, step_id, kind, signal_key, status, payload_json, expires_at, created_at, delivered_at`）。
- **新表 `run_message_queue`**：持久化 Steering / Follow-up 队列（`id, conversation_id, run_id, mode ('steer'|'follow_up'), content, attachments_json, request_id, status ('queued'|'consumed'|'paused'|'returned'|'cancelled'), created_at`）。
- **新表 `tool_approvals` & `tool_approval_grants`**：持久化待审批记录（关联 `run_signals`）与会话级精确放行规则。

### 11.2 `StreamEvent` 增量

```typescript
| { type: 'tool.approval.pending'; conversationId: string; timestamp: number; approval: PendingToolApproval }
| { type: 'tool.approval.resolved'; conversationId: string; timestamp: number; approvalId: string; decision: 'approve' | 'reject' | 'expired'; editedArgs?: Record<string, unknown> }
| { type: 'run.guardrail'; conversationId: string; timestamp: number; runId: string; kind: 'loop_warn' | 'loop_capped' | 'budget_warn' | 'budget_capped' | 'dangling_repaired'; detail: string }
| { type: 'run.queue.updated'; conversationId: string; timestamp: number; runId: string; items: QueuedRunInput[] }
| { type: 'run.state'; conversationId: string; timestamp: number; runId: string; state: 'running' | 'waiting_signal' | 'sleeping' | 'resuming'; phase?: 'model' | 'tool'; wakeAt?: number; restartCount?: number }
```

### 11.3 REST API

```text
# 运行中打断与 Steering / Follow-up 队列
POST   /api/conversations/:id/runs/:runId/queue
       body: { mode: 'interrupt' | 'steer' | 'follow_up', content: string, attachmentIds?: string[], requestId?: string }
       # mode='interrupt'：仅当目标 Run 当前无活跃工具执行且未挂起时，原子中止当前流式生成（保留半截回复）并立即以新消息启动新 Run；
       # 成功打断返回 { action: 'interrupted', message, runId }，其中 runId 是新 Run。
       # 若到达瞬间已进入工具执行/挂起态，则自动降级为 'follow_up' 入队并返回 { action: 'queued', item }，绝不强杀工具。
GET    /api/conversations/:id/runs/:runId/queue
PATCH  /api/conversations/:id/runs/:runId/queue/:itemId   # 编辑或取消排队项
POST   /api/conversations/:id/runs/:runId/resume          # 手动恢复 paused 队列或 interrupted Run

# 统一 HITL 审批与权限撤销
GET    /api/conversations/:id/pending-approvals
POST   /api/conversations/:id/pending-approvals/:approvalId
       body: { action: 'approve' | 'reject', editedArgs?: object, rememberScope?: 'exact' | null, reason?: string }
GET    /api/conversations/:id/approval-grants
DELETE /api/conversations/:id/approval-grants/:grantId
```

---

## 12. 审批、迁移与恢复默认值

1. **安全边界**：三档均执行路径与命令底线检查，关键 Bash 命令始终要求人工批准。Auto 评审异常或未明确允许低风险操作时转人工。
2. **旧字段兼容迁移**：`review → ask`，旧 `auto → full`。旧 API 字段继续按同一规则映射。
3. **评审模型**：在设置中显式选择供应商并填入模型。缺少模型或凭据时，Auto 转人工。
4. **重启后恢复**：`waiting_signal` 保持挂起并在收到信号后续跑。其他崩溃中断的 Run 默认标为 `interrupted`，用户可继续有检查点的运行。启用自动恢复后按工具重放策略和重启上限调度。

---

## 13. 分阶段实施

### Phase 1（P0 · 运行护栏 + Steering/Follow-up 操控 + Langfuse 基础增强）
- [x] **Langfuse 底座增强（`backend/app/observability.py`）**：为 `Observation` 增加 `extra_metadata`（合并更新）与 `level`（支持 `WARNING`），补齐 `anthropic_usage(...)`，确认 shutdown 生命周期调用 `flush_traces()`
- [x] 实现 `sanitize_messages_for_provider`（悬空 `tool_call` 原位补齐、孤儿 `tool_result` 清理、畸形 ID 规范化）并接入仅触发时上报的 `guardrail.dangling_repair` Langfuse span
- [x] 实现 L3 循环检测（结果感知指纹 + 延迟提醒 + 硬熔断剥离 `tool_calls`），接入 `guardrail.loop_detect` Langfuse span 与 Run `stop_reason="loop_capped"`，放开 `MAX_TURNS` 默认天花板
- [x] 实现 L3 单 Run Token 预算（含子 Run 累计 + 80% 预警 + 100% 软着陆封顶），接入 `guardrail.token_budget` Langfuse span 与 `stop_reason="budget_capped"`
- [x] 实现 `run_message_queue` 与 **Steering / Follow-up 队列**（入队/消费/失败暂停/Abort 退回草稿），接入 `queue.steer_inject` / `queue.paused` / `queue.returned` Langfuse span 及 Follow-up 跨 Trace `parent_queue_run_id` 关联
- [x] 落盘 `agent_runs.stop_reason`、发布 `run.guardrail` / `run.queue.updated` 事件并在 UI 可见展示

### Phase 2（P1 · 统一 HITL 审批 + Signal 持久化挂起 + 跨挂起 Trace 串联）
- [x] 新增 SQLite 表 `tool_approvals`、`tool_approval_grants`、`run_signals`、列 `conversations.approval_mode` / `agent_runs.trace_context_json` 及旧字段迁移
- [x] **Langfuse 跨挂起 Trace 串联**：在 `observability.py` 实现 `capture_trace_context()` 与 `trace_step(..., trace_context=...)`，Run 进入 `waiting_signal` 时正常收口当前 `agenthub.run.phase` span，Signal 唤醒时接回同一 `trace_id`
- [x] 实现 `HitlApprovalService` 并统一收口 `fs_write`、`bash`（及后续 `fs_edit` / 外部 MCP），接入 `hitl.approval` 与 `hitl.human_decision`（记录 `wait_ms`、`args_edited` 脱敏与授权结果，避免审批等待时间污染 LLM/工具耗时）
- [x] 将审批与 `ask_user` 从纯内存 `asyncio.Future` 改造为 **Signal 持久化挂起/唤醒**（服务重启后待审批卡自动恢复、批准即唤醒续跑），接入 `durable.suspend` / `durable.signal_deliver` Langfuse span
- [x] 前端升级 `Ask / Auto / Full` 三档切换、可编辑参数的统一审批卡与会话工具权限撤销列表

### Phase 3（P2 · Auto-LLM 风控 + Durable 步骤检查点与崩后自动续跑 + 全链路验证）
- [x] 实现 `Auto-LLM` 无工具风控评审器（严格 JSON schema 校验 + 8s 超时 `fail-closed` 回退 `ask`），**接入独立 `hitl.auto_review` Langfuse `generation`**（准确上报 model / usage 计费、`decision`/`risk`/`fallback_to_ask`、`budget_excluded=True` 与内容脱敏）
- [x] 为 `ToolDefinition` 引入 `replay_policy ('safe' | 'unsafe')`，实现 `run_steps` 每步原子落盘与 `checkpoint_json`（持久化循环窗口与 Token 预算）
- [x] 实现通用 `Sleep`（`wake_at` 定时器调度）与启动恢复扫描器（含 `restart_limit` 崩循环保护），接入 `durable.recover` / `durable.step_replay` Langfuse span 与恢复后 `agenthub.run.phase`（标注 `resumed=True, restart_count=K`）
- [x] 设置面板开放护栏阈值、默认 Token 预算、Auto-LLM 评审模型与重启续跑策略配置
- [x] 补齐后端 pytest（含崩溃恢复 + Langfuse 脱敏/故障隔离/Trace 连续性测试）、`eval/` 回归与 Playwright E2E 测试

### Phase 3.5（分阶段智能交互与设计系统对齐）
- [x] 在 `run.state` 中暴露运行阶段 `phase ('model' | 'tool')`，并支持 `mode='interrupt'` 服务端原子仲裁：无工具执行（纯思考/流式回答）时直接打断当前生成（保留已输出半截回复）并立刻响应新消息；若撞上工具执行则安全降级为 `follow_up` 入队，绝不误杀工具
- [x] 改造 `MessageInput` 运行中交互：无工具执行时不显示模式切换器，Enter / 发送直接打断重说；仅在有工具执行或 `waiting_signal`/`sleeping` 挂起态时显示 Deer-Flow 风格 shadcn `DropdownMenu`（默认「排队执行」，可切「调整当前任务」，含说明文案与勾选态）
- [x] 全量替换 `MessageInput`、`RuntimeControls` 与 `SettingsDialog` 中新增的裸原生 `<select>` / `<input type="checkbox">`，按 Deer-Flow `ToolApprovalMode` 风格统一使用 `src/components/ui/` 的 shadcn/ui 组件
- [x] 补齐统一审批下 `delegate_task` 修订反馈消息持久化与编辑参数后的 `tool_use` 展示/上下文回写
