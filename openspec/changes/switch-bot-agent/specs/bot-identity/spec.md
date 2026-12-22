## ADDED Requirements

### Requirement: Bot 默认 Agent 与私聊独立选择

系统 SHALL 允许用户为 Agent 型 Bot 选择已配置的 Agent。切换保留 Bot ID、身份文件、记忆授权、历史消息和工作区，原生会话按 Agent 隔离。

#### Scenario: 修改默认 Agent
- **WHEN** 用户在设置中将 review 从 WorkBuddy 切换为 Codex
- **THEN** 新私聊使用 Codex，已有私聊保留原 Agent，旧模型和推理强度不传给新 Agent

#### Scenario: 只切换当前私聊
- **WHEN** 用户在一段 review 私聊中选择另一位 Agent
- **THEN** 后续消息由所选 Agent 以 review 的身份回复，重新打开该聊天仍使用此选择，其他聊天与 Bot 默认配置不变

#### Scenario: 无效切换
- **WHEN** 目标不存在或 Bot 由编排驱动
- **THEN** 拒绝切换并保留原配置

#### Scenario: 任务尚未结束
- **WHEN** 私聊有运行中、暂停或排队的任务，用户尝试更换当前智能体
- **THEN** 返回 409，保留原执行者与待处理消息
