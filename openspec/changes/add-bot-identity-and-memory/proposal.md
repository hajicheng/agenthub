# Bot 独立身份与长期记忆提案

## Why

当前 Bot 的名称、职责和执行配置保存在主会话里，群聊又会复制一份成员配置。用户给 review 补充审查规则后，已有群聊可能仍按旧规则工作，新开的聊天也缺少统一的身份和记忆来源。

## What Changes

- 为每个 Bot 建立独立记录，保留旧主聊天，允许在同一 Bot 下另开聊天。每个聊天独立管理消息、工作区和审批。
- 用 `SOUL.md` 保存职责和工作方式，用 `MEMORY.md` 保存用户确认过的事实。设置页支持查看、修改、清除记忆和处理版本冲突。
- 单聊、群聊和手动添加的编排节点按稳定 ID 读取同一身份。一次运行锁定版本，下一次运行读取新配置。群聊和编排默认不携带私聊记忆。
- 保留已发布工作流副本、现有群成员顺序、点名规则、单节点聚合与历史发言署名。对失效引用提供修复入口。

## Capabilities

### New Capabilities

- `bot-identity` 定义身份归属、多个聊天、跨入口解析、旧数据迁移与运行版本。
- `bot-memory` 定义长期记忆的写入、读取范围、预算和遗忘行为。

### Modified Capabilities

沿用既有会话、工作区、上下文压缩和审批契约。本提案在 [现有 Bots 方案](../add-conversation-bots/design.md) 上增加两项能力。原方案中的群成员快照将仅用于历史展示与迁移。

## Impact

涉及 SQLite 启动迁移、FastAPI、AgentRunner、外部会话续接、工作流调度、Bots 侧栏及设置。首版使用本机存储和现有适配器，无新增模型调用或第三方依赖。

[开发设计](design.md) · [身份验收](specs/bot-identity/spec.md) · [记忆验收](specs/bot-memory/spec.md) · [实施清单](tasks.md)
