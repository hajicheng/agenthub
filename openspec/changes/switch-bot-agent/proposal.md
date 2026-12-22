## Why

已有 Bot 只能在创建时选择 Agent。用户需要保留同一身份和聊天记录，改用另一位已配置的 Agent 执行任务。

## What Changes

- 在 Agent 型 Bot 的执行配置中选择默认 Agent。
- 在 Bot 私聊中单独选择这段聊天的 Agent，保持其他聊天的选择。
- 切换时按目标 Agent 解析模型、推理强度和原生会话，保留 Bot 身份、记忆授权和工作区。

## Capabilities

### Modified Capabilities

- `bot-identity` 区分 Bot 默认执行配置与私聊当前选择。

## Impact

涉及 Bot 设置、私聊输入区、Bot 更新接口和运行身份解析。复用 Bot 与聊天已有的 Agent 字段。编排型 Bot 仍由节点配置执行方式。
