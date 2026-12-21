# 长对话的共享摘要、最近原文与检索

本次实现 Spec 13 Phase E.2 和 Spec 16 的当前会话检索。沿用 messages、messages_fts、conversation_context_summaries 与 provider_sessions，无新增表。

## 归属和可信度

摘要按来源记录用户或 Agent 名称、稳定 Agent ID、来源消息 ID、类别和内容。模型只提取要点并引用已有消息，服务端从原始记录绑定发言者。用户要求、用户决定、Agent 建议、执行报告、待解决问题分开。只有用户发言能作为用户决定。保留不同观点，变更决定要有用户来源。摘要是历史资料，原话、冲突和决策变更必须查原文。排除推理、工具原始数据、委派和工作流内部消息。

## 处理顺序

- 仅普通聊天触发。按会话串行处理，按创建时间和 SQLite rowid 排序，覆盖到具体消息。对已处理内容使用前一版摘要，新增部分分批处理，保留近期完整轮次。置顶单独提供，SQLite 原文和搜索索引保留。失败不得误推进进度。撤回或编辑已覆盖的消息时失效旧摘要。
- 默认按公共历史预算 24000 估算 token 判断。达到设置中的阈值（默认 75%）时保留近期完整轮次并自动生成共享摘要，原生线程报告用量达到 90% 时按需重新建立当前线程。手动压缩由 /compact 触发，返回摘要和可见提示。压缩后清理普通聊天旧线程，保留独立作用域。
- 自动模式默认本地提取，不额外发出模型请求。配置服务后由低成本模型生成结构化摘要。以来源校验结果为准，失败时明确标识本地摘录。默认摘要上限约 4000 估算 token。
- 常规提问使用摘要和最近原文。对原话、细节、旧决策或摘要不充分的提问，提示模型使用 search_chat_history 搜索当前会话的公开文本，返回消息 ID、发言者和相关片段。允许按消息 ID 读前后文，必要时用 read_agent_output 分页读取。限制返回量并脱敏，短词不匹配原始 parts。

## 验收

不同 Agent 同名或意见冲突仍可归属，用户修订优先。验证长输入、增量边界、同毫秒消息、压缩后继续对话、无密钥与模型异常、历史可检索、短词和隐私、线程隔离与控制接口。

## 配置与成本

| 后端环境变量 | 默认行为 | 可选值 |
| --- | --- | --- |
| `AGENTHUB_HISTORY_TOKENS` | 24000，最低 1024 | 未覆盖公开历史的估算预算，独立于模型真实窗口 |
| `AGENTHUB_SUMMARY_PROVIDER` | 自动压缩用 `local`，手动压缩用 `auto` | `local`、`auto`、`deepseek`、`openai`、`anthropic`、`volcano-ark` |
| `AGENTHUB_SUMMARY_MODEL` | DeepSeek 用 `deepseek-chat`，OpenAI 用 `gpt-4o-mini` | 服务支持的模型名 |

`local` 按顺序提取原文，优先保留首条、用户明确约束、不同发言者最近的发言及近期内容。长文本只取首尾。分类依靠关键词，不能可靠判断用户是否认可某条建议。若手动和自动都要求纯本地，显式设置 `AGENTHUB_SUMMARY_PROVIDER=local`。

`auto` 依次检查 DeepSeek 和 OpenAI 的已配置密钥。启用远程摘要后，前一版摘要与新增的已脱敏公开文本会发往选定服务。按约 24000 字符分批，可能产生多次收费调用。服务只接受来源消息中的连续引文，最终摘要按设置上限乘以 3 限制字符数，默认最多 12000 字符。保留原消息用于核对。多个 Agent 复用同一份摘要，仍各自消耗读取上下文的输入 token。原生线程重建仅在下次使用时发生。

## 归属示例和查证

```json
[
  {"messageId":"m2","role":"agent","agentId":"ag_a","agentName":"评审","kind":"suggestion","text":"建议使用 PostgreSQL"},
  {"messageId":"m3","role":"agent","agentId":"ag_b","agentName":"评审","kind":"suggestion","text":"建议使用 SQLite"},
  {"messageId":"m4","role":"user","mentionedAgentIds":["ag_b"],"replyToMessageId":"m3","kind":"decision","text":"我决定使用 SQLite"}
]
```

`mentionedAgentIds` 表示被提及者，`replyToMessageId` 指向回复对象。发言者只取消息记录的角色和 Agent ID，显示名按压缩时的数据读取。示例为模型摘录，本地模式只区分用户发言、疑似用户约束和 Agent 报告。

- 内置且具备读取 Agent 输出权限的 Agent 默认可检索。所有新建和已有的自定义 Agent 在普通聊天中自动获得此工具，不需要勾选，也不依赖工具预设。旧配置中的同名工具运行时去重。外部普通会话通过本地 MCP 使用相同的工具。
- 摘要有来源 ID 时可直接查 `{"messageId":"m3","before":1,"after":2}`。目标原文每次最多 1600 字符，继续读取时将 `nextTextOffset` 传入 `textOffset`。相邻消息和关键词命中各返回最多 400 字符。
- 缺少 ID 时可查 `{"keywords":["SQLite"],"role":"user","order":"newest"}` 核对用户最新决定。默认使用 SQLite FTS5 trigram，短词或无索引时在 text part 中做字面查询，无需向量化。是否发起查询由 Agent 根据提示决定。检索证据不足时应说明缺口。

## 设置页与运行时（Spec 13）

在「设置 → 上下文压缩」选择独立供应商和模型 ID，可选用已有自定义 Agent 的同供应商模型或输入 ID。四个供应商沿用全局密钥和环境变量，Anthropic 复用全局地址。不读取其他 Agent 的私有密钥或私有地址，不调用 Agent 本身。用户明确选择远程服务后，自动和手动入口共用该模型并可能产生费用。未选择时保留环境变量及原有默认值。

复用单行 app_settings 中的 guardrails_config，增加可选 compaction 对象。provider 可选 inherit、local、deepseek、openai、anthropic、volcano-ark。指定远程供应商须带 model。thresholdPercent 为 40 至 95 的整数，默认 75。maxTokens 为 500 至 8000 的整数，默认 4000，限制最终摘要估算长度。fallbackLocal 默认开启。关闭后，模型不可用或引用校验失败时，手动操作提示错误，自动操作跳过本次压缩。两者都不更新摘要边界或清空原生线程。设置从下一次压缩生效。
