# 同一会话中跨 Agent 的历史交接

## 问题与验收

在同一单聊中让 Codex 回答，再 @DeepSeek Harness 评论，最后 @Codex 评价。即使 Codex 恢复自己的原生线程，发给它的输入也必须包含 DeepSeek 的署名和公开回答。随后继续追问时不重复交接已收到的内容。单聊临时提及不修改成员或工作流绑定。

## 参考与约束

本地 t3code 版本 46a1884766 的 apps/server/src/orchestration-v2/ContextHandoffDelivery.ts 按原生线程筛选待交接记录，按消息 ID 去重，按预算裁剪，支持原生注入和在用户问题前附加历史。Adapters/CodexAdapterV2.ts 使用 historyResponseItems 生成原生输入。未找到单独的 t3code1 副本。

沿用 AgentHub Spec 13、27 的会话边界和路由。保留 SDK 恢复和新线程的历史回放。恢复时只补齐同一会话漏看的公开对话，标明来源，将历史与当前请求分开。不转发思考、工具原始数据、未完成回复或其他会话内容。委派和工作流节点维持原有隔离。

## 根因

修复前，Runner 已将同伴回答序列化为带名字的历史。外部适配器恢复原生线程后跳过全部历史，Codex 的 turn/start 只收到当前追问。原生线程本身没有其他 Agent 的轮次。

## 交接策略

参考同一版本的 packages/provider-core/src/server/handoffBudget.ts、ProviderTurnStartService.ts、ContextHandoffDelivery.ts 与 CodexAdapterV2.ts。AgentHub 普通聊天复用同一个会话 ID，不需要复制消息表或共享 Provider 的私有线程。

1. 按原生线程保存最近一次上下文用量，使用模型窗口、自动压缩阈值、当前请求和附件估算剩余空间。默认窗口 128000，默认交接上限 16000 估算 token，硬上限 64000 UTF-8 字节。预留后续工作空间。预算不足时检查新线程是否可容纳交接，均不足则明确报错。
2. 先保留最近用户问题、最近回答、首个问题，再由近到远选取完整消息，按原顺序交接。计入序列化开销和 256 字节余量。列出最近最多 20 个遗漏 ID，使用现有 read_agent_output 的 messages 视图按 ID、游标和 textOffset 分页。沿用 AgentHub 的公开消息边界，不复制原始工具结果和推理。
3. Codex 首选 thread/inject_items，仅在 -32601 时退回内联。其他原生适配器使用带来源的内联文本。命令不添加内联前缀。按线程保存待交接、已交接与遗漏记录，遇到不确定投递时不在旧线程重复注入。


## 数据流

1. `services/conversation_context.py` 从当前会话的摘要边界之后读取已完成的公开消息，标记消息 ID、同伴 ID 和附件估算值。外部普通聊天交给专用选择器统一裁剪，避免提前丢失可查询的 ID。其他路径沿用既有预算。
2. `services/external_sessions.py` 按会话、Agent、实例、续接标识、作用域和原生线程匹配。已有的 `provider_sessions.runtime_options_json` 增加内部字段 `_handoff`，兼容旧的 `_lastPeerId`。保存进度、最近一批选中的 ID、遗漏 ID 和可用的窗口数据，不重复保存消息正文。
3. `adapters/external/history.py` 新线程从完整候选集选取，恢复时只选进度之后的同伴回复和相关提问。交接进度覆盖本批已列为遗漏的消息，避免每轮重复尝试。跨轮需要原文时通过 MCP 查询。没有新增同伴消息时不生成交接块。
4. 调用前记录 `pending`。Codex 原生注入确认后写 `injected`，内联发送在收到 `message.end` 时写 `inline`。如果程序中断留下 `pending`，下次改开新线程并重新选择公开历史。底层若返回同一个旧线程则中止，避免重复投递。
5. 没有窗口数据时，按文本每四个 UTF-8 字节约一个 token 估算已使用空间。每张图片预留 8192，其他附件预留 4096。工作空间预留 16000，缺少用量时还要至少留四分之一窗口，预留最多半个窗口。剩余空间采用每个剩余 token 对应一个交接字节的保守算法。环境变量 `T3CODE_CONTEXT_HANDOFF_TOKEN_CAP` 可调整交接上限，实际仍受 64000 字节限制。估算值不能用于精确计费。

## 按需读取

使用已有 `read_agent_output` 工具。例如读取单条被省略的公开消息。

```json
{"conversationId":"<当前会话 ID>","view":"messages","messageId":"<遗漏 ID>","maxCharsPerItem":4000}
```

有 `nextTextOffset` 时，用它作为下一次的 `textOffset`。要查找未列出的消息，去掉 `messageId` 并按 `beforeCursor=nextCursor` 翻页。工具返回已脱敏的文本和代码，沿用原有权限。模型是否调用工具取决于具体请求和 Provider 的 MCP 支持。

## 回归验证

在 backend 目录执行以下命令。临时 SQLite 和本地 Codex 协议回放验证新旧协议、切换、重复追问、预算耗尽和不确定交接。MCP 测试验证长消息分页取回。无需真实模型凭据。

```powershell
.venv/Scripts/python.exe -m pytest -p no:cacheprovider -q tests/test_api_smoke.py tests/test_external_providers.py tests/test_agent_output_service.py -k "handoff or shared_history or long_peer or slash_command or history_prioritizes"
```
