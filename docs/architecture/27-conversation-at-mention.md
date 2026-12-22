# Spec 27 — 会话内 `@Agent` 临时直连对话

> **Status**：Implemented（已实现）
> **前置规格**：[`06-orchestrator-flow.md`](./06-orchestrator-flow.md)、[`26-conversation-default-workflow-dispatch.md`](./26-conversation-default-workflow-dispatch.md)
> **架构约定**：严格遵循 [`CLAUDE.md`](../../CLAUDE.md) 五层分层、安全护栏与单向数据流

---

## 1. 背景与目标

### 1.1 问题背景

Spec 26 落地后，绑定了工作流的会话默认直接按编排执行，大幅降低了日常触发编排的成本。但在实际多 Agent 协作中，用户经常需要在「主流程」之外临时向某个具体 Agent 单独提问或下指令，例如：

- 在绑定了 `Claude Code → Codex` 编排的会话里，只想临时问一句 `@Codex 这个报错是什么原因`，不想跑完整条编排，也不想每次手动点下拉框切「普通对话」再切回来；
- 在多 Agent 群聊里，想直接点名 `@Claude Code` 回复某条消息，跳过 Orchestrator 的拆任务流程。

另外，数据库 `messages.mentioned_agent_ids` 与前端 `Message.mentionedAgentIds` 字段早已预留，但目前始终写入空数组 `[]`，尚未接通交互与路由。

### 1.2 核心目标

- **键入 `@` 唤起 Agent 菜单**：在任意会话输入框键入 `@`，弹出类似 `/` 斜杠菜单的 Agent 选择浮层，支持键盘上下选择、回车插入。
- **单次直连，自动恢复**：带有 `@Agent` 的消息**直接由被 `@` 的 Agent 回复**（跳过当前会话绑定的工作流编排与群聊 Orchestrator）；**下一条不带 `@` 的消息自动恢复原会话默认模式**（编排继续走编排，群聊继续走 Orchestrator）。
- **零数据库 Schema 迁移**：直接复用已有的 `messages.mentioned_agent_ids` 列持久化本次 `@` 目标。

### 1.3 本期不做（Out of Scope）

- 不包含 `@工作流` 或 `@工作区文件` 引用（后续按需独立扩展）。
- 不支持单条消息同时并发拉起多个被 `@` 的 Agent 写同一个工作区（本期单条消息命中多个 `@Agent` 时仅直连**首个有效目标**，避免多 CLI 无锁并发写盘冲突）。

---

## 2. 核心行为与路由契约

### 2.1 消息发送路由优先级（后端单一事实源）

在 [`backend/app/services/conversation_service.py`](../../backend/app/services/conversation_service.py) 的 `send_message()` 中，统一按以下优先级判定本次消息的派发目标：

```mermaid
flowchart TD
    A["POST /api/conversations/{id}/messages"] --> B{"是否为 /deploy 命令？"}
    B -- 是 --> C["handle_deploy_command()"]
    B -- 否 --> D{"是否为显式 /workflow 命令？"}
    D -- 是 --> E["handle_workflow_command()"]
    D -- 否 --> F{"是否解析到显式 @Agent？"}
    F -- 是 --> G["校验目标 Agent 存在<br/>直连 agent_runner.start_run(agent_id=target)"]
    F -- 否 --> H{"conv.workflowId 非空 且 dispatchMode != 'chat'？"}
    H -- 是 --> I["默认按绑定工作流执行（Spec 26）"]
    H -- 否 --> J["原有普通对话：_resolve_responder + agent_runner.start_run"]
```

规则说明：
1. **显式斜杠命令优先**：`/deploy`、`/workflow ...` 仍保持最高优先级。
2. **显式 `@Agent` 次之（单轮覆盖）**：
   - 当请求携带有效的 `mentionedAgentIds`（或文本中解析出有效的 `@Agent`）时，本次消息**跳过绑定工作流与 Orchestrator**，直接由**首个有效目标 Agent** 执行 `agent_runner.start_run(agent_id=target_agent_id, conversation_id=conversation_id, trigger_message_id=message_id)`。
   - **不修改会话配置**：不会改变 `conversations.workflow_id`、`conversations.agent_ids` 或前端当前的 `dispatchMode`；下一条不带 `@` 的消息自动按原模式执行。
   - **无需在群内提前拉人**：允许 `@` 任意已存在于 `agents` 表中的 Agent（包括本机外部 Agent）；若目标 `agent_id` 不存在，返回 HTTP `400`（`指定的 Agent 不存在`）。
3. **与其他运行态的交互**：
   - **编排正在运行中（`WorkflowRun` 活跃）**：允许用户通过 `@Agent` 临时直连提问（与 Spec 26 允许切回「普通对话」一致），前端在输入框已命中 `@Agent` 时解除 `blocked` 发送禁用。
   - **普通顶层 `AgentRun` 正在运行中**：若用户在输入框输入 `@另一个Agent`，前端不应将其送入旧 Agent 的 `queueRunInput`（避免把 `@Codex` 错发给正在回复的 `Claude Code`），而是直接提示「请先等待或停止当前回复后再 @ 其他 Agent」。

### 2.2 `@Agent` 解析策略（结构化优先 + 文本兜底）

为兼容包含空格的 Agent 名称（如 `Claude Code`、`DeepSeek Harness`）并避免把邮箱（`foo@bar.com`）误判为 `@mention`：

1. **前端结构化提交（主路径）**：
   - 用户从 `@` 菜单选中某个 Agent 后，输入框在光标处插入 `@<AgentName> `，同时在组件内记录 `selectedMentions: Array<{ id: string; name: string }>`。
   - 发送前过滤出其 `@<AgentName>` 仍存在于最终消息正文中的项，按在正文中**首次出现的位置排序**并去重，作为 `mentionedAgentIds: string[]` 随请求提交。
2. **后端校验与纯文本兜底**：
   - 若请求体传入非空 `mentionedAgentIds`：校验均为 `agents` 表中存在的有效 ID（去重保序），直接采用。
   - 若请求体未传 `mentionedAgentIds`（例如直接调用 REST API、手打 `@Codex` 未点菜单、或编辑重发）：后端按**词边界规则**解析文本中的 `@<name>`：
     - `@` 前必须是行首或空白字符（排除 `a@b.com`）；
     - 按系统中已有 Agent 的 `name`（大小写不敏感，优先匹配当前会话成员，其次全局 Agent，按名称长度降序最长匹配），名称后须紧跟空白、常见标点或行尾。
   - 解析结果写入 `messages.mentioned_agent_ids`（JSON 数组），单轮直连取 `mentioned_agent_ids[0]`。

### 2.3 编辑重发与重新生成兼容

1. **`edit_and_resend_latest_user_message`**：
   - 编辑后重新解析新内容的 `@Agent`：
     - 若新内容包含有效 `@Agent` → 直连新 `@` 的 Agent，不校验 Orchestrator；
     - 若用户编辑时删掉了 `@Agent` → 自动恢复会话原派发逻辑（绑定工作流走编排，普通对话走原 Responder）。
2. **`regenerate_latest_response`**：
   - 读取最新用户消息的 `mentioned_agent_ids`：
     - 若非空且目标 Agent 仍存在 → 由 `mentioned_agent_ids[0]` 重新生成，而不是错路由回 Orchestrator。

---

## 3. 接口与类型契约变更

### 3.1 后端 REST API

#### `POST /api/conversations/{conv_id}/messages`（[`backend/app/routers/conversations.py`](../../backend/app/routers/conversations.py)）

**请求体扩展**：

```json
{
  "content": "@Codex 帮我看下这个报错的原因",
  "parentMessageId": null,
  "attachmentIds": [],
  "dispatchMode": "workflow",
  "mentionedAgentIds": ["ag_codex"]
}
```

- `mentionedAgentIds`: 可选 `list[str]`；若传入非列表或包含非字符串元素，返回 `400 Invalid mentionedAgentIds`。
- 响应体维持原普通 Agent 运行格式：`{ "messageId": "msg_...", "runIds": ["run_..."] }`（HTTP `202`）。

### 3.2 前端 API 类型（[`src/lib/api.ts`](../../src/lib/api.ts)）

```ts
export interface SendMessageBody {
  dispatchMode?: MessageDispatchMode
  content: string
  parentMessageId?: string
  attachmentIds?: string[]
  mentionedAgentIds?: string[]
}
```

---

## 4. 后端详细改动设计

### 4.1 [`backend/app/services/conversation_service.py`](../../backend/app/services/conversation_service.py)

1. **`insert_user_message()`**：
   - 将 `mentioned_agent_ids` 参数从硬编码 `'[]'` 改为 `json.dumps(message.get("mentionedAgentIds") or [], ensure_ascii=False)`。
2. **新增 `_resolve_mentioned_agents(conn, conv, content, explicit_ids)`**：
   - 若 `explicit_ids` 非空：查库校验每个 ID 存在，保序去重返回；存在无效 ID 时抛 `ValueError`。
   - 否则：从 `content` 按词边界匹配（`(?:^|\s)@`）+ 最长名称匹配（当前会话成员优先，其次全局 `agents`），返回命中的 ID 列表。
3. **`send_message()`**：
   - 新增参数 `mentioned_agent_ids: list[str] | None = None`。
   - 在 `deploy_intent is None and workflow_intent is None` 分支中，先解析 `resolved_mentions = _resolve_mentioned_agents(...)`：
     - 若 `resolved_mentions` 非空：`responder = resolved_mentions[0]`，跳过默认工作流与 `_resolve_responder(conv)`；
     - 否则沿用现有 Spec 26 逻辑（绑定工作流走编排 / 普通对话走 `_resolve_responder`）。
   - 将 `resolved_mentions` 写入 `msg_record["mentionedAgentIds"]`。
4. **`edit_and_resend_latest_user_message()` & `regenerate_latest_response()`**：
   - `edit_and_resend_latest_user_message`：若编辑后的新内容解析出 `@Agent`，跳过 Orchestrator 前置校验并由 `send_message` 直连目标 Agent。
   - `regenerate_latest_response`：若 `latest_user["mentionedAgentIds"]` 非空，校验首项存在后将其作为 `responder`。

### 4.2 [`backend/app/routers/conversations.py`](../../backend/app/routers/conversations.py)

- `post_message` 读取并校验 `body.get("mentionedAgentIds")`，传入 `send_message(..., mentioned_agent_ids=mentioned_ids)`。

---

## 5. 前端 UI 与交互设计

### 5.1 新增 `@Agent` 选择菜单组件（`src/components/mention-menu.tsx`）

复用 [`src/components/slash-command-menu.tsx`](../../src/components/slash-command-menu.tsx) 的定位与键盘交互范式：

- **分组与排序**：
  1. **当前会话成员**（`conversation.agentIds` 中的 Agent，展示 `<AgentAvatar />` + 名称 + `adapterName` 徽标）；
  2. **其他可用 Agent**（工作区中其余 Agent，按名称排序）。
- **过滤**：按 `name`、`id`、`adapterName`、`description` 大小写不敏感子串过滤。
- **空态**：无匹配项时自动隐藏菜单，不阻塞正常输入。

### 5.2 输入框集成（[`src/components/message-input.tsx`](../../src/components/message-input.tsx)）

1. **触发检测（`detectMentionTrigger(text, cursor)`）**：
   - 查找光标前最后一个 `@`，要求 `@` 位于位置 `0` 或前一个字符为空白（`\s`）；
   - `@` 到光标之间的 `query` 不含换行符，长度上限 40；
   - 若同时命中 `/` 触发，以距离光标更近者为准，两个菜单严格互斥。
2. **键盘与选中行为**：
   - 菜单展开时：`ArrowUp` / `ArrowDown` 切换高亮，`Enter` / `Tab` 插入 `@<AgentName> ` 并记录到 `selectedMentions`，`Esc` 关闭菜单；
   - 输入法合成期间（`isComposing`）不截获按键。
3. **直连提示与发送控制**：
   - 当正文已包含有效 `@Agent` 时：
     - 若当前会话处于「编排模式」，输入框上方显示轻量提示条（如 `本次将直连 <AgentName> 回复（跳过编排，下条恢复）`），且即使 `activeWorkflow` 正在运行也**允许发送**；
     - 若当前有普通 `activeRun` 正在运行，且目标 `@Agent` 与 `activeRun.agentId` 不同，拦截发送并提示先停止当前回复，避免错入旧 Agent 队列。
   - 发送成功后清空 `selectedMentions`，不改动 `dispatchMode`。

### 5.3 消息气泡 `@Agent` 高亮（[`src/components/message-item.tsx`](../../src/components/message-item.tsx)）

- 当用户消息 `message.mentionedAgentIds.length > 0` 时，根据 `agents[id]?.name` 将正文中对应的 `@<AgentName>` 渲染为紧凑高亮样式（如 `rounded bg-primary/12 px-1 py-0.5 font-medium text-primary`），便于在聊天流中一眼区分「走编排的消息」与「单点 `@` 某 Agent 的消息」。

---

## 6. 变更文件清单

| 层级 | 文件路径 | 改动摘要 |
|---|---|---|
| L3 后端 | [`backend/app/services/conversation_service.py`](../../backend/app/services/conversation_service.py) | `insert_user_message` 持久化 `mentioned_agent_ids`；新增 `_resolve_mentioned_agents`；`send_message` / `edit` / `regenerate` 支持 `@Agent` 直连路由 |
| L3 后端 | [`backend/app/routers/conversations.py`](../../backend/app/routers/conversations.py) | `post_message` 解析校验 `mentionedAgentIds` |
| L4 前端 | [`src/lib/api.ts`](../../src/lib/api.ts) | `SendMessageBody` 新增 `mentionedAgentIds?: string[]` |
| L5 前端 | `src/components/mention-menu.tsx`（新增） | `@Agent` 弹出选择菜单（当前会话成员优先 + 全局 Agent 分组） |
| L5 前端 | [`src/components/message-input.tsx`](../../src/components/message-input.tsx) | `@` 触发检测、键盘选择、直连提示、发送携带 `mentionedAgentIds`、运行态边界保护 |
| L5 前端 | [`src/components/message-item.tsx`](../../src/components/message-item.tsx) | 用户消息内 `@Agent` 高亮渲染 |
| 规范同步 | [`openspec/specs/orchestrator/spec.md`](../../openspec/specs/orchestrator/spec.md) & [`CLAUDE.md`](../../CLAUDE.md) | 补充显式 `@Agent` 单轮跳过 Orchestrator/编排的契约与 Spec 27 索引 |

---

## 7. 测试与验收计划

### 7.1 后端自动化测试（`backend/tests/`）

1. **绑定编排会话 `@Agent` 单轮直连**：绑定工作流的会话发送 `@Codex 解释报错`（带/不带 `mentionedAgentIds`），断言跳过工作流、直接启动 `Codex` 的 `AgentRun`、`messages.mentioned_agent_ids` 落库 `["ag_codex"]`；紧接着发送不带 `@` 的普通消息，断言自动恢复走绑定工作流。
2. **群聊 `@Agent` 跳过 Orchestrator**：群聊中发送 `@前端工程师 看下样式`，断言直接启动前端 Agent，未触发 Orchestrator；下一句不带 `@` 恢复走 Orchestrator。
3. **带空格名称与邮箱防误判**：发送 `@Claude Code 检查一下` 命中 `Claude Code`；发送 `发邮件到 test@codex.dev` 不触发 `@mention`。
4. **无效 Agent ID 校验**：传 `mentionedAgentIds: ["not_exist"]` 或非法类型，断言返回 `400`。
5. **显式命令优先级**：发送 `/workflow 编排A -- @Codex 任务` 仍走 `/workflow` 命令而非单点直连。
6. **编辑重发与重新生成**：对带 `@Agent` 的消息点重新生成，断言仍由被 `@` 的 Agent 生成；编辑并删掉 `@Agent` 后重发，断言恢复原会话路由。

### 7.2 前端与端到端手工验收

1. 在绑定工作流的会话输入框键入 `@`，弹出 Agent 菜单（当前会话成员排在顶部），支持方向键筛选与回车插入 `@<AgentName> `。
2. 插入后输入框提示「本次将直连 \<AgentName\> 回复」，按 Enter 直接由该 Agent 回复，消息气泡中 `@<AgentName>` 高亮显示；再发一条不带 `@` 的消息，自动恢复走编排。
3. 输入邮箱 `user@example.com` 不误弹 `@` 菜单；编排运行中可通过 `@Agent` 临时提问。
4. 运行 `pnpm typecheck`、`pnpm lint` 与后端 `pytest` 全部通过。
