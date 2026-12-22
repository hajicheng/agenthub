# AgentHub 并行 Worktree 隔离与 Agent 双向交互开发文档

> **文档目的**：在已完成 [28-inter-agent-output.md](./28-inter-agent-output.md)（Phase 1~4：受控读取、事件等待、异步并行委派与合并唤醒、结构化输出）的基础上，补齐多 Agent 实战协作中最关键的两大能力：
> 1. **模块一：并行子 Agent 的 Git Worktree 隔离**（解决多子 Agent 并行写代码/跑测试互相覆盖冲突的问题）；
> 2. **模块二：Agent 间双向交互**（支持对已完成/运行中的子任务或平级 Agent 追问与发消息；支持子 Agent 提问向父 Agent 唤醒与代答）。

---

## 模块一：并行子 Agent 的 Git Worktree 隔离

### 1.1 背景与现状分析

AgentHub 目前已具备以下可复用资产：
- `backend/app/workflow/worktree.py`：`WorktreeCoordinator` 已实现了按仓库加锁（`asyncio.Lock`）、`git worktree prune`、`git worktree add -B`、自动暂存提交并收集 `diffStat / diff`（20 KB 上限）以及清理目录保留分支的完整逻辑。
- `backend/app/services/fs_service.py`：`workspace_for_worktree()` 已将文件工具（`fs_read / fs_write / fs_glob / fs_grep / fs_list / bash / deploy_workspace`）与审批基线（`hitl_approval._approval_workspace()`）统一路由到隔离路径，但**目前只查询 `workflow_node_runs.worktree_path`**。

缺口在于：`delegate_task(mode="async")` 派发出的多个并行子 Agent 目前共享同一个工作区目录，并发修改代码会产生文件覆盖、Git 索引锁冲突和脏测试环境。

### 1.2 核心需求

1. **`delegate_task` 新增隔离模式参数**：
   - `isolation: "shared" | "worktree"`（默认 `"shared"`，向后兼容）。
   - `worktreeBaseRef`（可选字符串，默认当前 `HEAD`；仅允许本地有效 Git ref，禁止以 `-` 开头防止 Git 参数注入）。
2. **前置校验与降级策略**：
   - 当 `isolation == "worktree"` 时，校验当前会话工作区必须是有效 Git 仓库（`is_git_repo(cwd)`）；非 Git 仓库直接返回明确错误 `Worktree isolation requires a Git repository workspace`（不静默降级为 `shared`，避免破坏调用方预期）。
   - 若当前会话为 `sandbox` 模式且尚未初始化为 Git 仓库，需拒绝并返回提示。
3. **独立 Worktree 与分支生命周期**：
   - 目录位置：`<data_dir>/worktrees/delegated/<conversation_id>/<task_id>`（或复用 `WorktreeCoordinator` 统一目录规范）。
   - 分支命名：`agenthub/task-<safe_task_id>`。
   - 继承关系：若父 Agent 对同一个子任务发起**追问（模块二 `task_follow_up`）**，子 Agent 必须**复用同一个 worktree 路径与分支**，而不是重新切一个干净副本。
4. **工具与审批沙箱自动路由**：
   - 在 `agent_runs` 或 `delegated_tasks` 上持久化 `worktree_path`、`worktree_branch`、`worktree_base_commit`。
   - 扩展 `fs_service.workspace_for_worktree()`：除查询 `workflow_node_runs` 外，同步查询 `delegated_tasks`（或统一读 `agent_runs.worktree_path`），使内置工具、外部 Provider（`inp.workspace_path`）及 `hitl_approval` 审批基线全部自动锁定在子任务的 worktree 目录内。
   - **安全约束**：子 Agent 在 `sandbox` 模式下的审批级别仍受 `workflow_approval_mode` 约束（`full` 降级为 `auto`），且 `assert_path_within_workspace` 严格禁止逃逸出该 worktree 路径。
5. **终态产物收集（Commit + Diff）**：
   - 子 Run 进入终态时（`complete / failed / aborted`），在 `settle_task` 之前（异步线程内，**不可阻塞 SQLite 写事务**）调用 `worktrees.collect(tree)`：
     - 将工作区未提交改动自动 `git add -A && git commit --no-verify` 到子任务专属分支（不污染主分支）；
     - 收集 `branch`、`commit`、`baseCommit`、`diffStat`、`diff`（裁剪至 20 KB，`diffTruncated` 标记）、`changedFiles` 列表，落库到 `delegated_tasks.worktree_result_json`。
   - 若子任务被 `task_cancel` 取消，仍保留其分支供排查，或按清理策略回收目录。
6. **结果透出与清理工具**：
   - `task_status`、`read_agent_output(view="summary")` 与 `list_agent_runs` 返回中新增可选字段：
     ```json
     "worktree": {
       "path": "...",
       "branch": "agenthub/task-xxx",
       "baseCommit": "abc123",
       "commit": "def456",
       "diffStat": "2 files changed, 45 insertions(+), 12 deletions(-)",
       "changedFiles": ["backend/app/foo.py"],
       "diffTruncated": false
     }
     ```
   - 新增只读/管理能力：
     - `read_agent_output` 可支持 `view: "diff"`（或通过 `messageId: "diff:<runId>"` 复用 30 KB 预算 + `textOffset` 分段续读完整 patch，避免一次性把大 diff 塞爆父 Agent 上下文）。
     - `worktree_cleanup`（或会话归档/删除时自动触发）：调用 `git worktree remove --force` 清理磁盘工作树目录，默认**保留分支**（可选 `deleteBranch: true` 删除已合并分支）。

### 1.3 数据库变更（模块一）

在 `backend/app/db/bootstrap.py` 中增量迁移：
- `agent_runs` 新增列：`worktree_path TEXT`（统一 Workflow 与 Delegated Task 的 worktree 路径查询入口，简化 `workspace_for_worktree`）。
- `delegated_tasks` 新增列：
  - `isolation TEXT NOT NULL DEFAULT 'shared'`
  - `worktree_path TEXT`
  - `worktree_branch TEXT`
  - `worktree_base_commit TEXT`
  - `worktree_result_json TEXT`

### 1.4 工程注意点（避坑清单）

1. **禁止在 SQLite `db_tx()` 事务内执行 `git` 子进程**：`git add / commit / diff` 耗时长，必须在 `_finalize_run` 打开写事务**之前**通过 `asyncio.to_thread` 完成 `worktrees.collect()`，再将收集结果随 `settle_task` 一次性写入 DB。
2. **复用并泛化 `WorktreeCoordinator`**：将 `backend/app/workflow/worktree.py` 抽离或扩展为公共服务 `backend/app/services/worktree_service.py`（Workflow 保留兼容导入），支持 `create_for_task(conversation_id, task_id, repo_cwd, base_ref=None)` 与单任务清理 `cleanup_path(path)`。
3. **Windows 路径与文件锁**：Windows 下若子进程尚未完全退出，`shutil.rmtree` 或 `git worktree remove` 可能报 `PermissionError`；清理需在 `command_scopes` 与外部 Provider 进程完全退出后执行，并做重试兜底。
4. **跨任务 `external_sessions` 隔离**：当子 Run 使用 `isolation="worktree"` 时，`ExternalProviderAdapter` 的 `workspace_path` 必须是该 `worktree_path`，且 `session_scope_key` 绑定到根任务（如 `delegate:<root_task_id>`），防止外部 CLI 在主目录误写文件。

---

## 模块二：Agent 间双向交互（追问 / 跨 Agent 发消息 + 子提问联动）

### 2.1 子模块 2A：对子任务追问与跨 Agent 发消息

#### 场景需求
1. **父 Agent 对已完成的子任务追问（复用上下文与 Worktree）**：
   - 子 Agent 跑完后，父 Agent 审阅结果发现遗漏细节（例如“再补一个边界单测”或“解释一下第 40 行改动”），不需要重新 `delegate_task` 从零读仓库，而是直接复用该子任务的会话上下文（`provider_sessions` / 历史消息）与独立 worktree 继续执行。
2. **并排 Agent 之间主动发消息 / 纠偏**：
   - 并排运行的 Agent A 可以向同会话（或受控跨会话）的 Agent B 发送一条消息：若 B 空闲则启动新一轮；若 B 正在运行则按 `mode` 入队（`queue`）或中途插话（`steer`）。

#### 工具契约：`send_to_agent`（同时覆盖子任务追问与并排发消息）

- **工具名称**：`send_to_agent`
- **`replay_policy`**：`"unsafe"`（会产生副作用，需幂等保护）
- **暴露范围**：加入 `WORKSPACE_TOOL_NAMES` 与 `provider_mcp.py` 的 `TOOLS`

**入参 Schema**：
```json
{
  "type": "object",
  "properties": {
    "taskId": {
      "type": "string",
      "description": "目标委派任务 ID（父 Agent 追问子任务时优先传此项，自动继承其 worktree 与会话上下文）。"
    },
    "runId": {
      "type": "string",
      "description": "目标 Agent Run ID（并排 Agent 互发消息时传此项，与 taskId 二选一）。"
    },
    "message": {
      "type": "string",
      "minLength": 1,
      "description": "要发送给目标 Agent 的指令或问题。"
    },
    "mode": {
      "type": "string",
      "enum": ["auto", "queue", "steer"],
      "default": "auto",
      "description": "auto: 目标空闲则立即启动新轮次，运行中则入队；queue: 排在当前轮次之后；steer: 中途纠偏（仅目标运行中有效）。"
    },
    "deliveryMode": {
      "type": "string",
      "enum": ["sync", "async"],
      "default": "async",
      "description": "仅追问子任务（taskId）有效：async 立即返回新 taskId 并在完成后唤醒父 Run；sync 最多阻塞等待 timeoutMs。"
    },
    "timeoutMs": {
      "type": "integer",
      "minimum": 1000,
      "maximum": 45000,
      "default": 30000
    },
    "outputSchema": {
      "type": "object",
      "description": "可选：要求目标本轮提交符合 Draft 2020-12 的结构化输出。"
    },
    "artifactIds": {
      "type": "array",
      "items": { "type": "string" }
    }
  },
  "required": ["message"],
  "additionalProperties": false
}
```

**出参结构**：
```json
{
  "targetRunId": "run_new_or_active",
  "targetAgentId": "agent_coder",
  "action": "started | queued | steered",
  "taskId": "task_followup_123",
  "status": "running | queued",
  "next": "Completion will wake this run. Do not poll task_status."
}
```

#### 关键实现规则
1. **发送者身份标记（防提示词冒充用户）**：
   - 写入目标消息或 `override_prompt` 时，由服务端强制前置不可伪造的发送者头：
     > `[AgentHub: this message was sent by agent "<senderName>" (run <senderRunId>), not by the user.]`
   - 防止目标 Agent 把另一个 Agent 的消息误当成人类最高权限指令。
2. **权限只缩不扩（Mode Ceiling）**：
   - 校验发送方会话/Run 的 `approval_mode`（`ask < auto < full`）与 `workspace.mode`（`sandbox < local`）。
   - **禁止提权**：低权限 Run（例如 `ask` 模式或 `sandbox` 模式）不得向高权限 Run（如 `full` / `local`）发送 `send_to_agent` 指令，直接拒绝返回 `Cannot send to a higher-privilege run`。
   - 禁止向自身当前 Run 发送（`targetRunId == ctx.run_id` 拒绝）。
3. **子任务追问的上下文与 Worktree 继承**：
   - 当传 `taskId` 且目标子任务已处于终态（`complete / failed / cancelled`）时：
     - 校验 `_owner(db, task, ctx)`（仅原父 Run 链路可追问）；
     - 创建新的子 Run（`parent_run_id = ctx.run_id`、`parent_queue_run_id = old_child_run_id`），复用原 `worktree_path`、`worktree_branch` 与外部 Provider 的 `session_scope_key`（如 `delegate:<root_task_id>`）；
     - 写入一条新的 `delegated_tasks` 记录（记录 `root_task_id`），复用现有 Phase 3 的合并唤醒机制（`settle_task` → `_schedule_wake`）；
     - 内置 Adapter（Custom / Claude）在 `build_history_for` 中沿 `parent_queue_run_id` 加载该子任务之前的消息历史，实现真正的连续追问。
   - 当 `taskId` 仍在 `running` 状态时：
     - `mode="queue"` 或 `"auto"`：向子 Run 的 `run_message_queue` 插入一条 `follow_up` 消息；
     - `mode="steer"`：插入 `steer` 消息由运行中子 Run 消费。
4. **并排 Agent 互发（传 `runId`）**：
   - 校验目标 `runId` 存在、满足跨会话开关（默认建议**仅限同会话内**，跨会话写需额外显式开启 `allow_cross_conversation_write`，默认关闭）及权限上限；
   - 不建立父子 `delegated_tasks` 唤醒关系（避免环路唤醒），发送方如需结果，使用 `wait_agent_run` + `read_agent_output`。
5. **审批策略**：
   - 在 `ask` 审批模式下，追问已获批的子任务（同 `agentId` + 同 `worktree`）可配置为免重复审批或走轻量审批；跨 Agent 首次发送仍遵循会话 `approval_mode`。

---

### 2.2 子模块 2B：子 Agent 提问向父 Agent 唤醒与代答

#### 背景与痛点
目前子 Agent 调用 `ask_user` 时，会通过 `pending_questions` / `run_signals` 将自身挂起为 `waiting_signal` 并向前端推 `ask_user.pending`。在同步委派下用户能立刻看到；但在**异步并行委派**场景下，如果子 Agent 问了一个父 Agent 本身就知道答案的澄清问题（例如“接口字段用 camelCase 还是 snake_case？”），子 Agent 会一直干等人工回答，父 Agent 却收不到通知，导致整个并行编排卡死。

#### 核心安全红线（参考 T3 Code `t3_pending_request`）
- **仅允许父 Agent 代答 `ask_user` 提问（`kind == "question"`）**；
- **严禁任何 Agent 代审批权限请求**（`fs_write`、`bash`、`tool_approval`、`dispatch_plan` 等必须由人类用户在 UI 中审批），`list_pending_requests` 可只读展示审批阻塞状态供父 Agent 感知，但 `respond_pending_request` 必须硬拒绝所有非 `question` 类型请求。

#### 新增工具 1：`list_pending_requests`
- **工具名称**：`list_pending_requests`
- **`replay_policy`**：`"safe"`（只读，免审批）
- **暴露范围**：`TASK_TOOL_NAMES`（仅拥有委派能力的父 Agent 可见）

**入参 Schema**：
```json
{
  "type": "object",
  "properties": {
    "taskId": { "type": "string", "description": "按指定委派任务筛选。" },
    "runId": { "type": "string", "description": "按指定子 Run 筛选。" }
  },
  "additionalProperties": false
}
```

**出参结构**：
```json
{
  "requests": [
    {
      "requestId": "sig_or_pq_xxx",
      "kind": "question",
      "canRespond": true,
      "taskId": "task_1",
      "runId": "run_child_1",
      "agentId": "agent_coder",
      "createdAt": 1734300000000,
      "questions": [
        {
          "header": "命名风格",
          "question": "返回字段使用哪种命名？",
          "options": [
            { "label": "camelCase", "description": "与现有前端保持一致" },
            { "label": "snake_case", "description": "与 Python 后端一致" }
          ],
          "multiSelect": false
        }
      ]
    },
    {
      "requestId": "sig_approval_yyy",
      "kind": "tool_approval",
      "canRespond": false,
      "taskId": "task_2",
      "runId": "run_child_2",
      "agentId": "agent_coder",
      "toolName": "bash",
      "summary": "Waiting for user approval (agents cannot approve permission requests)."
    }
  ]
}
```

#### 新增工具 2：`respond_pending_request`
- **工具名称**：`respond_pending_request`
- **`replay_policy`**：`"unsafe"`
- **暴露范围**：`TASK_TOOL_NAMES`（仅父 Agent 可见）

**入参 Schema**：
```json
{
  "type": "object",
  "properties": {
    "requestId": { "type": "string", "minLength": 1 },
    "answers": {
      "type": "object",
      "description": "按问题原文（question）映射到所选 label（单选 string，多选 string[]）或自由文本。",
      "additionalProperties": true
    },
    "note": {
      "type": "string",
      "maxLength": 4000,
      "description": "可选补充说明。"
    }
  },
  "required": ["requestId", "answers"],
  "additionalProperties": false
}
```

**校验与执行流程**：
1. 根据 `requestId` 查找挂起请求（兼容 `run_signals` 持久化问题信号与 `pending_questions` 内存存储）。
2. **硬性权限校验**：
   - 若请求类型不是 `question`（如 `tool_approval`），直接拒绝：`Agents cannot approve permission requests; only the user can.`；
   - 校验目标 `runId` 对应的 `delegated_tasks` 属于当前调用方（`_owner(db, task, ctx)`），禁止跨树/跨会话代答。
3. **答案校验与落库**：
   - 复用 `hitl_approval.answer_question`（或在 `pending_questions.answer` 处标记 `answeredBy: "agent"`, `answeredByRunId: ctx.run_id`）；
   - 唤醒挂起的子 Run（`agent_runner.resume_signal(child_run_id)` 或 resolve `Future`）；
   - 通过 `event_bus` 发布 `ask_user.resolved`（附带 `answeredBy: "agent"`），前端弹窗自动关闭并展示“已由主 Agent 代答”。

#### 服务端自动唤醒器：`DelegatedQuestionReactor`
新增 `backend/app/runner/delegated_question_reactor.py`（随 FastAPI lifespan 启动/关闭）：
1. 订阅 `event_bus` 上的 `ask_user.pending`、`ask_user.resolved`、`run.state` 事件。
2. 当收到 `ask_user.pending` 且对应 `runId` 属于 `delegated_tasks`（`mode == 'async'` 且 `status == 'running'`）时：
   - 沿 `parent_queue_run_id` 找到当前最新的活跃/已完成父 Run；
   - 若父 Run 未中止/失败，向父 Run 的 `run_message_queue` 写入一条带去重 `request_id = f"child-question:{requestId}"` 的系统唤醒消息（`mode = 'queue'`）：
     > `Child task <taskId> (run <childRunId>) asked a question (requestId: <requestId>). Call list_pending_requests to inspect it. Answer with respond_pending_request if you know the answer from context, otherwise ask the user.`
   - 调用 `agent_runner._schedule_wake(conversation_id, parent)` 唤醒父 Agent。
3. **自动撤回（防陈旧唤醒）**：
   - 当收到 `ask_user.resolved`（人类用户在 UI 里抢先回答了）或子 Run 进入终态时，将 `request_id = f"child-question:{requestId}"` 且状态仍为 `queued / paused` 的队列项自动更新为 `cancelled`，并 `publish_queue`。

---

## 3. 涉及文件与模块改动清单

| 模块路径 | 所属模块 | 改动说明 |
| :--- | :--- | :--- |
| `backend/app/services/worktree_service.py` | 模块一 | **新建**（从 `workflow/worktree.py` 泛化）：支持委派任务 worktree 创建、收集 commit/diff、单任务回收 |
| `backend/app/workflow/worktree.py` | 模块一 | 薄封装复用 `worktree_service.py`，保持 Workflow 零破坏 |
| `backend/app/services/fs_service.py` | 模块一 | `workspace_for_worktree` 同步支持 `agent_runs.worktree_path` / `delegated_tasks.worktree_path` |
| `backend/app/db/bootstrap.py` | 模块一 & 二 | `agent_runs` 增 `worktree_path`；`delegated_tasks` 增 `root_task_id / isolation / worktree_*` 列；`app_settings` 增 `allow_cross_conversation_write`（默认 `0`） |
| `backend/app/runner/orchestration_graph.py` | 模块一 | `DelegationRequest` 新增 `isolation`、`worktreeBaseRef` 及安全校验 |
| `backend/app/runner/agent_runner.py` | 模块一 & 二 | 委派前建 worktree、收尾前异步 `collect`、支持 `send_to_agent` 启动/续接子 Run、更新系统协作 Prompt |
| `backend/app/runner/delegated_tasks.py` | 模块一 & 二 | 透出 `worktree` 元数据、实现 `task_follow_up` / `send_to_agent`、子任务取消时联动撤回提问唤醒 |
| `backend/app/runner/delegated_question_reactor.py` | 模块二 | **新建**：监听 `ask_user.pending / resolved`，自动唤醒父 Run 并在人类抢答/终态时撤回队列项 |
| `backend/app/services/agent_output_service.py` | 模块一 | 支持 `read_agent_output(view="diff")` 或 `messageId="diff:<runId>"` 分段续读 worktree patch |
| `backend/app/tools/output_tools.py` & `types.py` | 模块一 & 二 | 注册 `send_to_agent`、`list_pending_requests`、`respond_pending_request`、`worktree_cleanup` |
| `backend/app/services/provider_mcp.py` | 模块一 & 二 | 将上述新工具按权限加入 `TOOLS`（同时优化 `submit_output` 仅在当前 Run 存在 `output_schema_json` 时暴露） |
| `backend/app/main.py` | 模块二 | FastAPI lifespan 启动与停止 `DelegatedQuestionReactor` |
| `docs/architecture/01-core-entities.md`、`docs/architecture/02-stream-events.md`、`docs/architecture/07-tools.md`、`docs/architecture/08-db-schema.md` | 模块一 & 二 | 同步新增字段、工具与事件契约 |

---

## 4. 实施顺序与测试验收标准

### 推荐实施顺序
1. **Step 1（模块一 · Worktree 隔离）**：泛化 `worktree_service.py` → 扩展 `workspace_for_worktree` 与 `delegated_tasks` → 打通 `delegate_task(isolation="worktree")` 与终态 `collect` / `diff` 续读 → 补单测。
2. **Step 2（模块二 2A · `send_to_agent`）**：先打通父 Agent 凭 `taskId` 追问已完成子任务（继承上下文与 worktree + 合并唤醒），再补齐并排 Agent 凭 `runId` 互发（带发送者标记与权限上限校验）。
3. **Step 3（模块二 2B · 子提问联动）**：实现 `list_pending_requests` / `respond_pending_request`（硬拒绝审批类）+ `DelegatedQuestionReactor` 自动唤醒与撤回。

### 测试清单（Pytest）

**模块一测试（`backend/tests/test_delegated_worktree.py`）**：
1. 两个并行 `delegate_task(mode="async", isolation="worktree")` 同时修改同一文件的不同内容，验证彼此零冲突、主分支工作区保持干净、各自生成独立分支与 `diffStat`。
2. `fs_read / fs_write / bash` 与 `hitl_approval` 均被锁定在对应 worktree 路径内，尝试 `../` 越权读写被拒绝。
3. 非 Git 仓库调用 `isolation="worktree"` 明确报错不降级；非法 `worktreeBaseRef`（如 `--exec=...`）被拒绝。
4. 超大 diff（> 30 KB）通过 `read_agent_output` 分段续读完整还原。
5. `worktree_cleanup` 删除磁盘目录后分支仍保留，可继续 `git diff` / 合并。

**模块二测试（`backend/tests/test_inter_agent_interaction.py`）**：
1. **子任务追问**：子任务完成后父 Agent 调 `send_to_agent(taskId=..., message=...)`，验证新子 Run 复用原 worktree 与上下文历史，且完成后正常合并唤醒父 Run。
2. **并排互发与权限红线**：
   - 同权限并排 Run A 向空闲/运行中 Run B 发送消息，验证 B 收到的消息包含 `[AgentHub: this message was sent by agent ...]` 头；
   - `ask` 模式 Run 尝试向 `full` 模式 Run 发消息被拒绝；自发消息被拒绝。
3. **子提问唤醒与代答**：
   - 异步子 Run 调用 `ask_user`，`DelegatedQuestionReactor` 自动向父 Run 队列写入唤醒项；
   - 父 Run 调用 `list_pending_requests` 看到问题并调用 `respond_pending_request` 后，子 Run 恢复运行并完成；
   - 若人类先于父 Run 在 UI 回答，队列中的提问唤醒项自动变为 `cancelled`；
   - 父 Run 尝试用 `respond_pending_request` 批准子 Run 的 `fs_write` / `bash` 权限审批请求，被硬性拒绝。
