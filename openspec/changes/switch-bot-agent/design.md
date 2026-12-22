# Bot 执行配置

## 默认智能体

在 **Bot 设置 → 执行配置** 选择智能体、模型和推理强度，保存后新私聊使用新配置。群聊和编排下次解析该 Bot 时使用更新后的默认配置。执行中的身份快照不改写。

`PATCH /api/bots/{botId}` 接受 `expectedRevision`、`agentId` 和可选的 `modelId`、`reasoningEffort`。更换智能体时清除未显式指定的旧默认参数。原有私聊沿用各自的 `conversations.agent_ids`，原先继承的模型参数按旧 Agent ID 保存，已有显式覆盖优先。

## 当前私聊

打开输入框下方的模型菜单，选择 **当前对话智能体**。选择仅作用于这段聊天，重新打开后仍然有效。切回某个智能体时恢复该聊天对它的模型偏好。

`PATCH /api/conversations/{id}/bot-agent` 接受 `agentId`，返回更新后的 `conversation`。仅限启用中的 Agent 型 Bot 私聊。存在活动任务、暂停任务或排队消息时返回 409。普通聊天、群聊、编排型 Bot 和不存在的智能体均不能通过此接口切换。

私聊按聊天成员选择执行者，仅当执行者与 Bot 默认智能体相同时继承其模型和推理强度。复用原会话 ID、工作区和记忆授权，Provider 会话仍按 Agent 隔离。
