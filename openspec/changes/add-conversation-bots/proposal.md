## Why

常用 Agent 和编排会被最近对话淹没。用户需要一个长期可找到的联系人，能在不影响原编排的情况下持续接收任务。

## What Changes

- 将 Bots 放在编排上方的独立页签，支持单聊和多 Bot 群聊。
- 编排提供「选择 Bots」区域，用户点选单个 Bot 或群聊后加入一个可执行节点。
- 可用单个 Agent 或编排创建 Bot，也可在画布将已保存的版本发布为 Bot。

## Capabilities

### New Capabilities

- `conversation-bots` 管理 Bot 会话和工作流发布副本。

### Modified Capabilities

无。普通对话与编排的默认行为保持兼容。

## Impact

FastAPI 会话创建、SQLite 兼容迁移、工作流仓库、侧栏、创建弹窗与编排画布。无新增依赖。
