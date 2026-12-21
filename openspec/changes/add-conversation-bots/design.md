# Bots 开发文档 · 单聊、群聊与画布节点

## Context

对话已经拥有工作区、消息历史和审批边界。编排画布负责编辑，绑定会话默认将消息送入工作流。Bot 是用户反复联系的固定入口，沿用这一执行路径。

## Goals / Non-Goals

- 左侧导航依次为对话、Bots、编排。Bots 页签内分为可折叠的单聊和群聊。每个 Bot 对应一个持久会话，支持置顶、改名、归档、恢复、删除。未归档 Bot 只在 Bots 出现。
- 单 Agent Bot 使用单聊。编排 Bot 从已保存的工作流生成可编辑副本。创建后直接打开，等待第一条消息。
- 这一阶段仅支持手动对话。后续依次考虑任务记录与审批聚合、长期记忆与定时任务、外部事件。暂不增加独立调度器或默认开放外部入口。

## Decisions

### 入口和交互

1. 「Bots → +」使用独立的 Bot 创建窗口。先定义头像、名称与职责，再选择本机智能体、模型、推理强度或已有编排，按需关联项目。默认使用独立沙箱和逐项询问权限。仅列出当前实例支持的模型与推理选项。
2. 「编排 → 发布为 Bot」等待画布变更保存，锁定所选编排，显示预览并预填名称。取消无副作用。同步冲突或版本变化时提示重新打开。
3. 创建成功切回 Bots，展开侧栏并激活新 Bot。聊天、查看编排、产物、审批及停止使用现有组件。归档后仅在已归档分组显示。

### 接口和持久化

扩展 POST /api/conversations，isBot 默认 false。Bot 必须提供非空 title 和唯一来源，单 Agent 提交 mode=single 与一个 agentIds 元素，工作流提交 workflowId 和 workflowRevision。boundPath 可选，复用目录安全检查。返回 201 和 conversation，workflowId 指向新副本。无效输入返回 400，版本冲突返回 409。

SQLite 在 conversations 增加 is_bot INTEGER NOT NULL DEFAULT 0。启动时兼容旧库，普通会话读取为 false。所有列表和更新响应保持 isBot 标识。复用会话 ID，无需独立的 Bot 事件协议。

### Bot 身份与执行配置

浏览器实测截图见[新建 Bot](screenshots/bot-profile.png)和[搜索模型与推理强度](screenshots/bot-models.png)。截图使用隔离数据库和模拟模型目录。实际可选项取决于本地配置，外部供应商可在选择器中手动刷新模型列表。

创建请求可带 botProfile（avatar、purpose）和 botLaunch（modelId、reasoningEffort、approvalMode）。头像支持内置形象或本地上传缩略图。职责最多 4000 字符。bot_profile_json 保存独立身份，名称复用会话标题。单 Agent 的模型和推理覆盖写入 runtime_overrides_json，审批策略沿用会话策略。编排的各节点使用原节点配置。创建失败整体回滚。

AgentRunner 在 Bot 主会话与编排节点的系统提示中加入名称及职责。普通会话、独立委派及共享 Agent 定义保持不变。旧 Bot 可继续使用默认头像和空职责。首次打开显示本地欢迎区，无需发起模型请求。

### 群聊

参考 Orca 的 `src/shared/bots/bot-group-mentions.ts` 与 `src/main/bots/bot-group-delivery.ts`。在 Bots 的群聊区点加号，选至少两位名字不同的现有 Bot，设置群名和默认回复者。单个 Bot 可以由 Agent 或已发布编排驱动。禁止群中再套群。

`POST /api/conversations/bot-groups` 接收 `{title, botIds, defaultBotId}`。服务端确认每项是未归档的 Bot，按选择顺序保存身份和模型快照，引用 Agent 或已发布的工作流。群聊另建工作区，默认逐项审批，不复制个人历史、密钥、项目路径和授权。成员后续改名不会改变群内已有身份。

发送时按 @名字 选择一位或多位成员，@everyone 或 @所有人 指定全员，未指定则按建群时的默认设置。每条用户消息只存一次。每个收件人独立运行，回复以 botId 区分，共用 Agent 的成员各有外部会话作用域。普通 Agent 群聊继续使用原来的主控逻辑。

### 从编排手动选择 Bots

1. 在编排顶部点[「选择 Bots」](screenshots/workflow-bot-picker.png)，切换全部、单个 Bot 或群聊，按名称、职责、成员搜索。打开、搜索、关闭都不写画布。点击条目才调用一次 addNode，支持保存、撤销、复制和连线。
2. 节点只保存 `kind=bot`、`botId`、标题及任务配置。执行时读取来源，来源已归档或删除则明确失败。选中节点后在检查器切换来源，可保留连线。可从检查器设置任务，缺省使用上游结果或初始输入。
3. 群聊节点按建群顺序让所有成员各处理一次，后一个成员看到前面成员的输出。聊天默认回复者只作用于聊天。下游读取 `text`、`json.members`、`artifactIds` 和 `usage`。成员失败时该节点失败。编排型成员走子工作流，复用递归检测和审批。
4. 验收测试见 [后端测试](../../../backend/tests/test_bot_groups.py) 和 [浏览器测试](../../../e2e/bots.spec.ts)。

### 发布事务

在同一个 SQLite 写事务中检查源版本、校验可执行图、递归复制子编排并改写引用、推导成员、创建会话与工作区。重复引用共享同一个新副本。复制时清除自动触发设置，不继承 Webhook 凭据或全局默认标识。失败回滚，沿用会话目录清理逻辑。

## Risks / Trade-offs

- 发布冻结的是当时的图与子图。Agent 配置仍按 ID 引用。副本以 Bot 前缀保留在编排库，可在画布直接编辑。再次发布建立新 Bot，不覆盖原会话。删除会话后保留副本，防止误删已被其他会话复用的编排。
- 本地目录由用户显式选择，多个会话可指向同一目录。审批仍由原执行链路处理。
- 验收需覆盖旧会话兼容、刷新与归档恢复、两种创建入口、源图编辑隔离、无效图与版本冲突、工作区失败回滚和消息实际派发。

## 实现位置与验证

| 模块 | 文件与职责 |
|---|---|
| 侧栏 | [sidebar.tsx](../../../src/components/sidebar.tsx) 按归档与 Bot 标识分组，共用会话操作 |
| 创建窗口 | [bot-create-dialog.tsx](../../../src/components/bots/bot-create-dialog.tsx) 处理身份、运行配置、编排预览与关联项目 |
| 运行配置 | [bot-agent-picker.tsx](../../../src/components/bots/bot-agent-picker.tsx) 搜索智能体与模型，[agent_runner.py](../../../backend/app/runner/agent_runner.py) 应用 Bot 职责与运行参数 |
| 群聊 | [bot-group.tsx](../../../src/components/bots/bot-group.tsx) 创建群聊，[bot_groups.py](../../../backend/app/services/bot_groups.py) 解析成员并分发 |
| 手动添加 | [workflow-bot-picker.tsx](../../../src/components/workflow/workflow-bot-picker.tsx) 搜索和选择，[workflow_engine.py](../../../backend/app/workflow/workflow_engine.py) 调度并聚合结果 |
| 画布 | [workflow-editor.tsx](../../../src/components/workflow/workflow-editor.tsx) 等待 WebSocket 保存完成，向弹窗传入确认后的编排 |
| 服务端 | [conversations.py](../../../backend/app/routers/conversations.py) 验证输入并控制事务，[repository.py](../../../backend/app/workflow/repository.py) 复制图与子图 |
| 消息 | [conversation_service.py](../../../backend/app/services/conversation_service.py) 延用普通消息、单轮提及和编排派发语义 |

在项目根目录执行以下检查。浏览器套件使用隔离数据库，运行前需确保配置的测试端口及 Next.js 开发目录可用。

```powershell
openspec validate add-conversation-bots --strict
uv --directory backend run python -m pytest tests/test_bot_groups.py tests/test_conversation_bots.py tests/test_conversation_mentions.py tests/test_workflows.py
pnpm typecheck
pnpm lint
pnpm exec vitest run src/components/workflow/workflow-conversation.test.ts src/stores/workflow-store.test.ts src/lib/ws
pnpm exec playwright test e2e/bots.spec.ts
```

### 后续阶段的边界

1. 任务与审批先复用本会话的运行记录和待办快照，再做跨 Bot 汇总。保留用户审批权限。
2. 定时与外部事件需要显式启用，设置独立的触发凭据、幂等键和并发限制。长期记忆需要定义每个 Bot 的可读写范围和清除入口。
3. 当一个 Bot 需要多条会话、跨 Bot 调度或更新已发布版本时，再将 Bot 身份与会话拆开。迁移时保留原会话作为主对话。
