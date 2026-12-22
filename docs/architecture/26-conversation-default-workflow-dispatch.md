# Spec 26 — 绑定工作流的会话默认按编排执行

> **Status**：Implemented（已实现）
> **前置规格**：[`24-workflow-orchestration.md`](./24-workflow-orchestration.md)、[`25-agent-first-workflow-canvas.md`](./25-agent-first-workflow-canvas.md)
> **架构约定**：严格遵循 [`CLAUDE.md`](../../CLAUDE.md) 五层分层、安全护栏与单向数据流

---

## 1. 背景与目标

### 1.1 当前痛点

在 Spec 24 / 25 落地后，用户在「新建对话」中可以直接选择（或自动预选全局默认的）工作流编排，并在 `conversations.workflow_id` 中建立绑定。但实际进入对话后存在明显的心智断层：

1. **绑定了编排却不走编排**：Spec 24 原约定「普通发送沿用聊天流程」，导致用户在绑定了编排的会话里直接打字回车，实际触发的是普通单聊/群聊（`AgentRunner`），并不会按画布编排执行；必须手动输入 `/workflow <任务>` 或点顶栏弹窗再填一遍输入才能触发。
2. **附件与引用被 `/workflow` 链路挡住**：当前 [`conversation_service.py`](../../backend/app/services/conversation_service.py) 仅在 `len(parts) == 1 and not parent_message_id and not attachment_ids` 时解析工作流触发，带图片/文件附件或引用回复时无法走编排。
3. **编排运行中缺少输入防重**：`MessageInput` 目前只感知 `AgentRun` 的运行态，不感知 `WorkflowRun` 的运行态；若直接放开默认按编排发送，用户连续发送容易并发拉起两套相同的本地 CLI 编排，造成工作区竞争。

### 1.2 核心目标

- **所选即所得**：只要会话绑定了工作流（`conversations.workflow_id != null`），在聊天框直接输入并发送消息，**默认直接按已绑定的编排执行**。
- **保留逃生舱**：无需解除工作流绑定，用户可在输入框旁一键切换「按编排执行（默认）」与「普通对话」，临时进行普通单聊/群聊。
- **向下兼容**：未绑定工作流的会话行为 100% 不变；`/deploy`、`/workflow <其他编排> -- <任务>` 等显式斜杠命令继续生效。

### 1.3 本期不做（Out of Scope）

- 不改造聊天气泡内的「实时编排进度卡片」（留作后续独立规格）。
- 不新增数据库表或迁移列（复用现有 `conversations.workflow_id`）。
- 不改变画布编辑器内手动启动、Cron、Webhook、子工作流的既有逻辑。

---

## 2. 核心行为与路由契约

### 2.1 消息发送路由优先级（后端单一事实源）

在 [`backend/app/services/conversation_service.py`](../../backend/app/services/conversation_service.py) 的 `send_message()` 中，统一按以下优先级判定本次消息的派发目标：

```mermaid
flowchart TD
    A["POST /api/conversations/{id}/messages"] --> B{"是否为 /deploy 命令？"}
    B -- 是 --> C["handle_deploy_command()"]
    B -- 否 --> D{"是否为显式 /workflow 命令？"}
    D -- 是 --> E["handle_workflow_command(target, inputText)"]
    D -- 否 --> F{"conv.workflowId 非空 且 dispatchMode != 'chat'？"}
    F -- 是 --> G{"会话是否有活跃 WorkflowRun 或运行中的普通顶层 AgentRun？"}
    G -- 是 --> H["拒绝重入（HTTP 409）"]
    G -- 否 --> I["默认按 conv.workflowId 启动编排"]
    F -- 否 --> J{"dispatchMode == 'workflow' 但未绑定？"}
    J -- 是 --> K["返回 HTTP 400（未绑定工作流）"]
    J -- 否 --> L["原有普通对话：_resolve_responder + agent_runner.start_run"]
```

规则说明：
1. **显式命令最高优先**：
   - `/deploy`（无附件、无引用）→ 走部署命令。
   - `/workflow ...`（无附件、无引用）→ 走 `parse_workflow_command`，允许用户临时通过 `/workflow <其他名称> -- <任务>` 触发非绑定编排。
2. **默认按编排派发**：
   - 当 `conv["workflowId"]` 非空，且 `dispatchMode` 为 `None`（省略）或 `'workflow'` 时，直接触发 `conv["workflowId"]`。
   - **不再校验 `_resolve_responder(conv)`**：即使该会话绑定的纯 Agent 编排里没有内置 Orchestrator，也能正常发送并触发工作流。
3. **显式切回普通对话**：
   - 当 `dispatchMode == 'chat'` 时，跳过默认工作流分支，走原有 `_resolve_responder` + `agent_runner.start_run`。
   - 若该会话未绑定工作流但前端显式传了 `dispatchMode == 'workflow'`，返回 `400`（`当前会话未绑定工作流，无法按编排执行`），防止静默误路由。

### 2.2 编排运行中防重策略

当本次消息命中「默认按编排派发」分支时：
- 在写入用户消息**之前**检查当前会话是否存在活跃的 `workflow_runs`（`status IN ('queued', 'running', 'waiting_approval')`）。
- 若存在活跃运行：
  - 后端不落库新用户消息，直接抛出冲突异常，路由层返回 **HTTP `409 Conflict`**，错误信息：`当前会话已有正在运行的编排，请等待完成或先停止后再发送`。
  - 前端捕获错误后保留草稿不丢失，并在输入框上方给出提示与「停止当前编排」操作入口。
- 若普通对话的顶层 AgentRun 仍在运行，默认编排发送同样返回 409。工作流节点和子任务不计入普通对话。
- 若用户切回 `dispatchMode == 'chat'`，不受工作流运行态拦截（由原有 `AgentRun` 运行态控制）。

### 2.3 附件与引用消息透传

当默认按编排派发时，允许消息携带 `attachmentIds` 与 `parentMessageId`：
- 组装传给 `workflow_engine.start(..., input_data=...)` 的输入载荷：
  ```python
  input_data = {
      "text": effective_text,
      "triggerMessageId": message_id,
      "attachmentIds": valid_attachment_ids,
      "parentMessageId": parent_message_id,
  }
  ```
- 无上游 Agent 的入口 Agent 节点加载本会话附件，后续节点不重复注入。覆盖提示词不影响附件传递。
- 若用户仅发送附件未输入文字（`content.strip() == ""` 且 `valid_attachment_ids` 非空），`effective_text` 自动拼接附件文件名列表（如 `"请处理以下附件：design.png, spec.md"`），避免入口 Agent 收到空输入。

---

## 3. 接口与类型契约变更

### 3.1 后端 REST API

#### `POST /api/conversations/{conv_id}/messages`（[`backend/app/routers/conversations.py`](../../backend/app/routers/conversations.py)）

**请求体扩展**：

```json
{
  "content": "帮我重构登录模块并补单测",
  "parentMessageId": "msg_xxx",
  "attachmentIds": ["att_xxx"],
  "dispatchMode": "workflow"
}
```

- `dispatchMode`: 可选，枚举 `'workflow' | 'chat'`，默认 `null`（省略时：已绑定工作流的会话按 `'workflow'`，未绑定按 `'chat'`）。
- 校验：若传入非 `'workflow'` / `'chat'` 的值，返回 `400 Invalid dispatchMode`。
- 状态码：
  - `202 Accepted`：派发成功（返回格式与现有 `/workflow` 命令一致：`{ messageId, runIds: [], messages: [systemNoticeMsg], workflow: { kind, workflowId, runId, message } }`）。
  - `409 Conflict`：默认编排发送时已有活跃 WorkflowRun 或普通顶层 AgentRun。
  - `400 Bad Request`：参数非法、未绑定工作流却强制 `dispatchMode='workflow'`，或普通聊天模式下缺少 Responder。

#### `POST /api/workflows/runs/{run_id}/control`

聊天页发送 `{"action":"cancel"}`。后端按运行 ID 查找所属工作流并调用 `workflow_engine.control`，返回 202 表示已受理。运行不存在返回 404，状态冲突返回 409，其他动作返回 422。最终状态由全局事件连接同步。

### 3.2 前端 API 类型（[`src/lib/api.ts`](../../src/lib/api.ts)）

在 `sendMessage` 参数类型中新增可选字段：

```ts
export type MessageDispatchMode = 'workflow' | 'chat'

export async function sendMessage(
  conversationId: string,
  body: {
    content: string
    parentMessageId?: string
    attachmentIds?: string[]
    dispatchMode?: MessageDispatchMode
  },
)
```

---

## 4. 后端详细改动设计

### 4.1 [`backend/app/workflow/triggers.py`](../../backend/app/workflow/triggers.py)

扩展 `handle_workflow_command` 支持接收可选的 `input_data: dict[str, Any] | None = None` 与 `trigger_message_id: str | None = None`：
- 当传入 `input_data` 时，直接透传给 `workflow_engine.start(chosen['id'], idempotency_key, input_data, conversation_id=conversation_id, trigger_type='message')`（确保包含 `text` 字段）。
- 当 `input_data` 为空时，沿用原有 `{'text': input_text}`，100% 向下兼容。
- 幂等键使用 `f'msg:{trigger_message_id}'`（有 `trigger_message_id` 时）或 `f'cmd:{uuid4().hex}'`，防止重试造成重复启动。

### 4.2 [`backend/app/services/conversation_service.py`](../../backend/app/services/conversation_service.py)

1. **`send_message()`**：
   - 新增参数 `dispatch_mode: Literal["workflow", "chat"] | None = None`。
   - 提取辅助判断：
     - `use_default_workflow = deploy_intent is None and workflow_intent is None and bool(conv.get("workflowId")) and dispatch_mode != "chat"`
     - 若 `dispatch_mode == "workflow"` 且 `not conv.get("workflowId")`，抛出 `ValueError("当前会话未绑定工作流")`。
   - 若 `use_default_workflow`：
     - 调用 `handle_workflow_command` 并传入完整的 `trigger_message` 和 `input_data`，使用消息 ID 构造幂等键。
     - `workflow_engine.start` 在同一个 `BEGIN IMMEDIATE` 事务中先查幂等键，再检查活跃工作流和普通顶层 AgentRun，写入用户消息并创建运行及节点记录。冲突时不写入消息，事务失败时一起回滚。提交后广播 `message.added`，再启动调度。
     - 返回 `{"messageId": message_id, "runIds": [], "messages": [wf_res["message"]], "workflow": wf_res}`。
   - 否则若 `deploy_intent is None and workflow_intent is None`：走原有 `_resolve_responder(conv)` + `agent_runner.start_run(...)`。
2. **`edit_and_resend_latest_user_message()`**：
   - 撤回前按 `trigger_message_id` 查询普通顶层 AgentRun。命中时校验 responder，并以 `dispatch_mode="chat"` 重发。否则沿用会话默认模式，纯外部编排无需 Orchestrator。显式命令仍然优先。
   - 返回值透传 `sent.get("messages")` 与 `sent.get("workflow")`，并在 `sent["runIds"]` 为空时安全跳过 `agent_runs` 的 `rollback_snapshot_json` 更新。

### 4.3 [`backend/app/routers/conversations.py`](../../backend/app/routers/conversations.py)

- `post_message` 读取并校验 `body.get("dispatchMode")`（仅允许 `None | "workflow" | "chat"`），传入 `send_message(..., dispatch_mode=dispatch_mode)`。
- 捕获 `RuntimeError`（活跃工作流冲突）返回 `status_code=409`；捕获 `ValueError` 返回 `status_code=400`。

---

## 5. 前端 UI 与交互设计

### 5.1 输入框模式切换器（[`src/components/message-input.tsx`](../../src/components/message-input.tsx)）

1. **状态管理**：
   - 读取当前会话的 `boundWorkflowId = conversation?.workflowId ?? null`。
   - 维护本地状态 `dispatchMode: MessageDispatchMode`：
     - 初始值：`boundWorkflowId ? 'workflow' : 'chat'`。
     - 当 `boundWorkflowId` 从无变有（用户在会话顶栏新绑定了工作流）时，自动切为 `'workflow'`；解绑时自动回退为 `'chat'`。
   - 订阅当前会话的活跃工作流运行：
     ```ts
     const activeWorkflowRun = useAppStore((s) =>
       Object.values(s.workflowRuns).find(
         (run) =>
           run.conversationId === conversationId &&
           ['queued', 'running', 'waiting_approval'].includes(run.status),
       ) ?? null,
     )
     ```
2. **模式切换胶囊（仅当 `boundWorkflowId` 非空时展示）**：
   - 位置：输入框工具区（附件按钮旁），使用现有 `DropdownMenu`（样式对齐现有的 `运行中发送方式` 菜单）：
     - 编排模式显示：`[Workflow 图标] 编排: <工作流名> ▾`（高亮主色边框或淡底，明确告知用户当前回车即跑编排）。
     - 普通模式显示：`普通对话 ▾`（中性灰色）。
   - 下拉菜单项：
     - **按编排执行（默认）**：说明「发送消息后直接按画布编排运行」
     - **普通对话**：说明「仅在本会话内按普通聊天发送，不解绑工作流」
     - 分隔线 + **在画布中查看/编辑**：一键打开该工作流画布
3. **Placeholder 与发送态**：
   - 当 `boundWorkflowId && dispatchMode === 'workflow'`：
     - 若 `activeWorkflowRun` 存在：
       - Placeholder：`编排「${workflowName}」正在运行中，可停止后重试或切回普通对话`
       - 显示「停止编排」按钮（调用 `controlWorkflowRun(activeWorkflowRun.runId, 'cancel')`）
       - 发送按钮置灰禁用，防止误触发 409。停止操作仅请求 §3.1 的 REST 接口。
     - 普通对话运行中切回编排时，保留暂停、中止等控制并禁用编排发送。名称加载期间显示「关联编排」。
     - 若空闲：
       - Placeholder：`按「${workflowName}」编排执行，Enter 发送，Shift+Enter 换行`
       - 发送时传 `dispatchMode: 'workflow'`
   - 当 `dispatchMode === 'chat'`：
     - 发送时传 `dispatchMode: 'chat'`（若 `boundWorkflowId` 存在）或省略（未绑定时），保持原有全部行为（包括运行中 `follow_up` / `steer` 队列）。
4. **斜杠命令提示文案微调**：
   - `/workflow` 命令说明更新为：`临时指定其他工作流运行：/workflow <名称或 ID> -- <任务>（已绑定会话直接发送即可执行）`。

### 5.2 新建对话弹窗提示（[`src/components/new-conversation-dialog.tsx`](../../src/components/new-conversation-dialog.tsx)）

- 当选中了工作流时，底部提示文案从「参与 Agent 由编排自动关联」微调为：**「创建后发消息默认按此编排执行」**，在创建前即建立准确预期。

---

## 6. 变更文件清单

| 层级 | 文件路径 | 改动摘要 |
|---|---|---|
| L3 后端 | [工作流引擎](../../backend/app/workflow/workflow_engine.py) | 在同一事务内检查冲突、保存消息并创建运行 |
| L3 后端 | [工作流路由](../../backend/app/routers/workflows.py) | 提供停止编排的 REST 接口 |
| L3 后端 | [`backend/app/workflow/triggers.py`](../../backend/app/workflow/triggers.py) | `handle_workflow_command` 支持 `input_data` 与 `trigger_message_id` 幂等键 |
| L3 后端 | [`backend/app/services/conversation_service.py`](../../backend/app/services/conversation_service.py) | `send_message` 增加默认工作流派发分支、活跃运行防重、附件/引用透传；兼容 `edit_and_resend_latest_user_message` |
| L3 后端 | [`backend/app/routers/conversations.py`](../../backend/app/routers/conversations.py) | `post_message` 解析校验 `dispatchMode`，`RuntimeError` 映射为 HTTP 409 |
| L4 前端 | [`src/lib/api.ts`](../../src/lib/api.ts) | `sendMessage` 参数补充 `dispatchMode?: 'workflow' | 'chat'` |
| L5 前端 | [`src/components/message-input.tsx`](../../src/components/message-input.tsx) | 新增编排/普通模式切换胶囊、动态 placeholder、活跃 `WorkflowRun` 状态与停止按钮 |
| L5 前端 | [`src/components/new-conversation-dialog.tsx`](../../src/components/new-conversation-dialog.tsx) | 底部提示文案同步为「创建后发消息默认按此编排执行」 |
| 文档 | [`docs/architecture/24-workflow-orchestration.md`](../../docs/architecture/24-workflow-orchestration.md) & [`CLAUDE.md`](../../CLAUDE.md) | 同步更新 Spec 24 Phase 1 描述与 CLAUDE.md Spec 索引 |

---

## 7. 测试与验收计划

### 7.1 后端自动化测试（`backend/tests/`）

1. **默认按编排触发**：绑定工作流的会话直接 `POST /api/conversations/{id}/messages`（不带 `dispatchMode`），断言返回 `202`、启动了 `workflow_runs` 且 `trigger_type == 'message'`、未调用普通 `AgentRunner`。
2. **显式切回普通对话**：同一会话传 `dispatchMode: 'chat'`，断言走普通对话路径并启动 `agent_runs`。
3. **未绑定工作流强制传 `workflow`**：未绑定会话传 `dispatchMode: 'workflow'`，断言返回 `400`。
4. **非法 `dispatchMode`**：传 `dispatchMode: 'invalid'`，断言返回 `400`。
5. **显式斜杠命令优先级**：绑定工作流 A 的会话发送 `/workflow B -- 任务`，断言启动的是工作流 B 而非 A；发送 `/deploy` 仍走部署命令。
6. **附件与引用透传**：绑定工作流的会话带 `attachmentIds` / `parentMessageId` 直接发送，断言正常启动编排且 `workflow_runs.input_json` 包含 `attachmentIds`、`parentMessageId`、`triggerMessageId`。
7. **并发重入拦截**：会话已有 `running` 状态的 `workflow_runs` 时再次默认发送，断言返回 `409` 且未写入重复用户消息。
8. **纯外部 Agent 编排无 Orchestrator**：会话仅含外部 Agent（Codex + Claude Code）且绑定工作流，直接发送与编辑重发均不报「需要 Orchestrator」。

### 7.2 前端与端到端手工验收

1. 新建对话时选择某编排（或使用全局默认编排），进入会话后确认输入框自动显示「编排: \<名称\>」且 placeholder 提示按编排执行。
2. 直接输入任务按 Enter，确认立即触发对应工作流，无需输入 `/workflow`。
3. 编排运行期间确认输入框显示运行提示与「停止编排」按钮；点停止后恢复可发送状态。
4. 点击模式胶囊切为「普通对话」，发送消息确认走普通聊天；点击顶栏解除绑定后模式胶囊自动消失。
5. 运行 `pnpm typecheck`、`pnpm lint` 与后端 `pytest` 全部通过。
