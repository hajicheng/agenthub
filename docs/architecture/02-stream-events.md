# Spec 02 — StreamEvent 协议

> 整个系统的「腰部」。L2 Adapter 产生事件 → L3 路由 → L4 WebSocket 推 → L5 store reducer 应用。**任何新 Adapter / UI 组件都必须围绕这套事件展开。**

---

## 设计原则

1. **细粒度**：run / message / part / tool / artifact / dispatch 各自有事件
2. **增量**：流式 part 用 `delta` 事件追加，不重传全量
3. **可恢复**：所有事件携带稳定 ID，前端崩溃重连后可补对账
4. **传输无关**：事件本身是纯数据，与 WebSocket 帧分开定义

---

## 事件类型全集

```typescript
// 所有事件的公共字段
interface BaseEvent {
  conversationId: string        // 必带，前端按此分发到对应会话桶
  timestamp: number             // unix ms，仅用于诊断
}

type StreamEvent = BaseEvent & (
  // —— Run 生命周期 ——
  | { type: 'run.start',    runId: string, agentId: string, triggerMessageId: string, parentRunId?: string }
  | { type: 'run.end',      runId: string, status: 'complete' | 'failed' | 'aborted' | 'interrupted', stopReason?: RunStopReason, error?: string }
  | { type: 'run.output_submitted', runId: string } // 事务提交后通知等待者，事件不携带输出正文
  | { type: 'run.state', runId: string, state: RunState, phase?: 'model' | 'tool', wakeAt?: number, restartCount?: number, canRollback?: boolean }
  | { type: 'run.guardrail', runId: string, kind: 'loop_warn' | 'loop_capped' | 'budget_warn' | 'budget_capped' | 'dangling_repaired', detail: string }
  | { type: 'run.queue.updated', runId: string, items: QueuedRunInput[] }
  | { type: 'tool.approval.pending', approval: PendingToolApproval }
  | { type: 'tool.approval.resolved', approvalId: string, decision: 'approve' | 'reject' | 'expired', editedArgs?: Record<string, unknown> }

  // —— Message 生命周期 ——
  | { type: 'message.start', messageId: string, agentId: string, runId: string, botId?: string, botName?: string }
  | { type: 'message.end',   messageId: string }
  | { type: 'message.added', message: Message }   // 用户消息：已落库后广播，让非发送方客户端实时插入
  | { type: 'message.removed', messageIds: string[], artifactIds: string[] }  // 撤回/编辑/重新生成删除消息后广播

  // —— Part 增量（核心，最高频）——
  | { type: 'part.start',  messageId: string, partIndex: number, part: MessagePart }
  | { type: 'part.delta',  messageId: string, partIndex: number, delta: PartDelta }
  | { type: 'part.end',    messageId: string, partIndex: number }

  | { type: 'conversation.updated', title?: string }
  | { type: 'background_task.updated', task: BackgroundTaskRecord }

  // —— 工具调用 ——
  | { type: 'tool.call',   messageId: string, callId: string, toolName: string, args: any }
  | { type: 'tool.output.delta', runId: string, messageId: string, callId: string, stream: 'stdout' | 'stderr', chunk: string, elapsedMs: number, truncated?: boolean }
  | { type: 'tool.result', messageId: string, callId: string, result: any, isError: boolean }

  // —— 产物 ——
  | { type: 'artifact.create', artifact: Artifact }
  | { type: 'artifact.update', artifactId: string, patch: Partial<ArtifactContent> }
  | { type: 'deploy.status', messageId: string, deployment: DeployStatusRecord }

  // —— Orchestrator 调度可视化 ——
  | { type: 'dispatch.plan',  runId: string, plan: DispatchPlanItem[] }
  | { type: 'dispatch.start', parentRunId: string, childRunId: string, taskId: string, agentId: string }
  | { type: 'dispatch.end',
      parentRunId: string,
      childRunId?: string,
      taskId: string,
      status: 'complete' | 'failed' | 'aborted' | 'skipped',
      error?: string }

  // —— Agent fs_write 审批（仅 review 模式发；详见 Spec 07） ——
  | { type: 'fs_write.pending',  pendingWrite: PendingWrite }       // agent 调 fs_write，等用户审批
  | { type: 'fs_write.resolved', pendingId: string, applied: boolean } // approve / reject / run abort

  // —— Agent bash 关键命令审批（详见 Spec 07） ——
  | { type: 'bash_command.pending',  pendingCommand: PendingBashCommand }
  | { type: 'bash_command.resolved', pendingId: string, approved: boolean }

  // —— Token usage 计量（adapter 在 run 结束前 emit）——
  | { type: 'run.usage', runId: string, usage: RunUsageEvent }

  // —— 心跳 ——
  | { type: 'heartbeat' }
)

interface RunUsageEvent {
  inputTokens: number
  outputTokens: number
  cacheCreationTokens: number    // Anthropic prompt cache 写入
  cacheReadTokens: number        // Anthropic prompt cache 命中；DeepSeek prompt_cache_hit_tokens 也映射到这
  lastInputTokens?: number       // 最近一次 input prompt 长度，UI 用作 ctx 仪表
  model?: string                 // 实际使用的模型 id
}

interface PendingWrite {
  id: string                    // pwr_<nanoid>
  conversationId: string
  agentId: string
  runId: string
  path: string                  // workspace 相对路径
  absolutePath: string
  oldContent: string | null     // null 表示新建文件
  newContent: string
  createdAt: number
}

interface PendingBashCommand {
  id: string                    // pbc_<nanoid>
  conversationId: string
  agentId: string
  runId: string
  command: string
  cwd: string
  reason: string
  createdAt: number
}

interface DispatchPlanItem {
  id: string                    // 子任务 id，如 't1'
  agentId: string
  task: string                  // 给该 agent 的具体任务描述
  dependsOn: string[]           // 前置任务 id 列表
}

type PartDelta =
  | { type: 'text.append',     text: string }
  | { type: 'code.append',     text: string }
  | { type: 'thinking.append', text: string }
  // 注：tool_use / tool_result / artifact_ref 不增量，整体替换或独立事件
```

---

## 事件流场景示例

### 场景 A：单聊，Agent 回复一段文字 + 一个产物

```
run.start         (runId=r1, agentId=cc)
message.start     (messageId=m1, agentId=cc, runId=r1)
part.start        (m1, 0, { type:'text', content:'' })
part.delta        (m1, 0, { type:'text.append', text:'好的，' })
part.delta        (m1, 0, { type:'text.append', text:'我为你写一个组件...' })
part.end          (m1, 0)
tool.call         (m1, c1, 'write_artifact', { ... })
artifact.create   ({ id:'a1', type:'web_app', ... })
tool.result       (m1, c1, { artifactId:'a1' }, false)
part.start        (m1, 1, { type:'artifact_ref', artifactId:'a1' })
tool.call         (m1, c2, 'deploy_artifact', { artifactId:'a1' })
tool.result       (m1, c2, { id:'dep1', status:'ready', previewPath:'/deployments/dep1' }, false)
deploy.status     (m1, { id:'dep1', status:'ready', ... })
part.start        (m1, 2, { type:'deploy_status', deployment:{...} })
part.end          (m1, 1)
message.end       (m1)
run.end           (r1, 'complete')
```

### 场景 B · 主 Agent 审批并委派一项任务

```text
run.start               (r1, lead)
message.start           (m1, lead, r1)
tool.call               (m1, c1, delegate_task)
dispatch.plan.pending   (pendingPlan.messageId=m1)
dispatch.plan.resolved  (messageId=m1, approved=true)
dispatch.plan           (runId=r1, messageId=m1, plan=[assignment])
dispatch.start          (parentRunId=r1, childRunId=r2, messageId=m1)
  run.start             (r2, worker, parentRunId=r1)
  message.start         (m2, worker, r2, parentRunId=r1)
  ...
  run.end               (r2, complete)
dispatch.end            (parentRunId=r1, childRunId=r2, messageId=m1, status=complete)
tool.result             (m1, c1, childRunId=r2, summary, artifactIds)
message.end             (m1)
message.start           (m3, lead, r1)
...
run.end                 (r1, complete)
```

委派事件用 `messageId` 区分同一主 Run 的不同任务。子 Agent 的 `message.start` 提供 `parentRunId`，供前端将它归入任务详情。

若某任务因上游失败 / 中止被跳过，不会有 `dispatch.start` / child `run.start`，只发：

```
dispatch.end      (parentRunId=r1, taskId=t3, status='skipped', error='Upstream task did not complete')
```

---

## artifact_ref part 的注入路径

`artifact_ref` part **不由 Adapter 直接 emit**，由 AgentRunner 在接到 `artifact.create` 后注入到当前 message 的 parts 末尾。完整流程：

```
1. Adapter: yield tool.call(callId, 'write_artifact', args)
2. Adapter 内部 toolRegistry.execute → tool handler 写入 artifacts 表，返回 { artifactId, ... }
3. Adapter: yield tool.result(callId, { artifactId, ... }, isError=false)
4. Adapter: 检测 result.value.artifactId 非空 → 从 DB 拉完整 artifact 行
            yield artifact.create({ artifact: <row> })

5. AgentRunner 消费事件流，接到 artifact.create:
   - 找到当前 message（最近一条该 runId 下的 streaming message）
   - 给 message.parts 末尾 push 一个 { type: 'artifact_ref', artifactId }
   - 补发一个 part.start 事件让前端 reducer 同步

6. 前端 reducer 接 part.start → 在 messages[id].parts[nextIndex] 写入 artifact_ref part
```

**为什么不让 Adapter 直接 emit `part.start(artifact_ref)`**：保持「Adapter 只翻译事件，不操心 message.parts 结构」的边界。Adapter 知道「我创建了一个 artifact」，但不应关心「这条 message 的下一个 partIndex 是几」。AgentRunner 是唯一持有 message 流的角色，所以它来注入。

**前端无差别处理**：part.start 事件不区分是 Adapter emit 的还是 Runner 补的，reducer 都按 partIndex 写入。详见 Spec 09。

代码位置：`src/server/agent-runner.ts` 内 `consumeStream` 的 `artifact.create` 分支。

## deploy_status part 的注入路径

`deploy_status` part 同样由 AgentRunner 注入，不由 Adapter 直接发 `part.start`：

1. Adapter 执行 `deploy_artifact` / `deploy_workspace` 工具，得到 `DeployStatusRecord`
2. Adapter emit `tool.result`
3. Adapter emit `deploy.status`
4. AgentRunner 接到 `deploy.status` 后，在对应 message 末尾 push `{ type:'deploy_status', deployment }` 并补发 `part.start`

部署状态不单独建表；它是对一次消息输出的可视化状态记录。

---

## 持久化 vs 透传

审批修改工具参数后，Runner 会用原 `messageId` 与 `callId` 再发一次 `tool.call`。持久化与前端都按这两个 ID 更新原工具调用，保留单条调用记录。

| 事件 | 是否落库 | 备注 |
|---|---|---|
| `run.*` | ✅ 落到 `agent_runs` 表 | start/end 更新 status |
| `message.start` | ✅ 创建 message 记录（parts=[]） | |
| `message.end` | ✅ 更新 status='complete' | |
| `message.added` | ❌ 透传 | user 消息已由 `sendMessage` 落库；此事件仅广播给其它客户端，前端按 id 幂等 upsert（详见下方「用户消息广播」） |
| `message.removed` | ❌ 透传 | 撤回/编辑/重新生成已在服务端删库；此事件仅广播 messageIds/artifactIds 让其它客户端幂等移除 |
| `part.start` | ✅ 写入 `messages.parts[i]` | parts 整体作为 JSON 更新 |
| `part.delta` | ✅ 追加到 `messages.parts[i].content` | 高频写，按 100ms 窗口合并落库（见下方「写入策略」） |
| `part.end` | ❌ 透传 | parts 状态由 part.start/delta 已足够 |
| `tool.call` | ✅ 写为 message.parts 里的 tool_use part | |
| `tool.result` | ✅ 写为 message.parts 里的 tool_result part | run 失败 / 中止时，AgentRunner 会为未配对 `tool_result` 的 `tool_use` 补发 `isError=true` 结果 |
| `artifact.*` | ✅ 落到 `artifacts` 表 | |
| `dispatch.*` | ❌ 透传（信息来自逐项委派和子 Run） | |
| `fs_write.pending` | ❌ 透传 | pending 队列存于内存单例（`src/server/pending-writes.ts`）；dev server 重启丢失，前端 mount 时拉一次兜底 |
| `fs_write.resolved` | ❌ 透传 | applied=true/false 由前端 store 用来移除对应 pending |
| `bash_command.pending` | ❌ 透传 | pending 队列存于内存单例（`src/server/pending-bash-commands.ts`）；前端 mount 时拉一次兜底 |
| `bash_command.resolved` | ❌ 透传 | approved=true/false 由前端 store 用来移除对应 pending |
| `run.usage` | ✅ 落到 `agent_runs.usage` JSON 列 | adapter 在 run 结束前 emit；前端 store 同步更新该 run 行 |
| `heartbeat` | ❌ 透传 | |

**写入策略**：流式 `part.delta` 高频，且每次写入都是整个 `parts` JSON（O(n²) 写放大），因此只改内存、按窗口合并落库。实现见 `src/server/message-parts-flusher.ts`：

- `part.delta` 只改 `consumeStream` 内的 `partsBuffer` 并标脏；`PART_DELTA_FLUSH_INTERVAL_MS`（100ms）窗口结束写一次
- `message.end` 把 `parts` 与 `status='complete'` 一起写入；`consumeStream` 退出（含抛错 / 中止）时 `dispose()` 强制刷盘
- 读消息快照（`listMessagesSnapshot`）前调用 `flushAllMessageParts()`，保证快照不比已推送的事件旧
- 写入使用同步 API（better-sqlite3），使快照读可以在一个同步块内完成

---

## WebSocket 帧协议

`workflow.run.updated` 在全局事件连接发布工作流运行摘要，包含 `conversationId`、`workflowId`、`runId`、`status`、`updatedAt` 和可选 `error`。由工作流调度的 `run.start` 携带 `workflowNodeRunId`，用于辨别画布节点和普通聊天的运行控制。

本地 Web 与 Electron 客户端通过 GET /api/health 获取 backendPort，直连 FastAPI 的 ws://127.0.0.1:<backendPort>/api/ws/events。每帧都是一条 JSON 文本消息，timestamp 使用 Unix 毫秒时间戳。

| 类型 | 字段 | 用途 |
|---|---|---|
| request | type、id、method、data、timestamp | 客户端发出请求 |
| response | type、refId、method、code、message、data?、timestamp | refId 对应请求 id，code 为 0 表示成功 |
| notification | type、method、eventId、data、timestamp | method 为 stream.event，data 承载 StreamEvent |

客户端在每次建连后先完成 init，再接受业务请求。SDK 默认请求超时 15 秒，每 15 秒以 ping 请求保活。非零响应码以 `WebSocketRequestError` 暴露 `code` 和 `method`。断线时取消在途请求，以 1 至 10 秒指数退避重连，联网恢复或页面重新可见时可提前重试。关闭码 1008 默认停止重连，调用方可以通过 `shouldReconnect` 根据错误、连接状态和关闭信息决定是否重试。

服务端按连接串行发送响应和通知。应用关闭时向仍活跃的连接发送 1001 并释放订阅，最多等待 5 秒。

---

## 断线恢复

EventBus 为每个事件分配单调 seq，通过通知的 eventId 字段发送 `<bootId>-<seq>` 游标，并维护有界回放缓冲。

1. 首次连接发送 `init.data = { lastEventId: null }`，从当前游标开始接收实时事件。重连时发送最近已接收的游标。
2. 服务端在同一临界区选取待补发事件并注册订阅。可补发时先按序发出缺失通知，再回复 `{ mode: 'replay', latestEventId }`，随后发出实时事件。
3. 游标来自旧进程、已超出缓冲范围或格式无效时，服务端回复 `{ mode: 'resync', latestEventId }`，随后发出实时事件。
4. 客户端收到 resync 后调用 `resetForStreamResync()` 并重拉会话列表、当前会话消息和运行快照及待审批项，同时暂存到达的通知。
5. 当前会话快照返回 eventId。快照落地后，客户端丢弃该会话已被快照覆盖的消息模型事件，按序应用其他排队事件。

握手期间收到的通知按序转交，并用最后一条通知的游标续订。`resync` 先启动快照恢复，再转交这些通知。

已知边界：`consumeStream` 先 `await persistEvent` 再 `publish`，两者之间隔一个微任务；若快照读恰好落在这个间隙，该事件会被重复应用一次（仅影响前端显示，DB 正确，刷新即恢复）。

---

## 不要做的事

- ❌ 不在事件中携带完整产物内容（用 `artifact.create` 单独事件 + 后续用 id 引用）
- ❌ 不为单个事件类型设计「事件 + 反向事件」（除生命周期 start/end 外）。状态机越简单越好
- ❌ 不在 Adapter 里发 `dispatch.*` 事件——这是 Orchestrator 调度器（AgentRunner 内部）的职责
- ❌ 不在事件 payload 里塞跟该事件无关的「全局状态」字段
- ❌ 不在 `part.delta` 里传完整 `text`（增量违反原则会导致后期重传放大）

---

## 兼容性

新增事件类型时：
1. 在 `StreamEvent` 联合类型中追加
2. 前端 reducer 增加 case；未实现的 case **必须** `default: ignore`（不报错）
3. 后端 EventBus 不需要改动（pass-through）

废弃事件类型时：
1. 先打 `@deprecated` 注释，保留至少 1 个版本
2. 验证所有 producer 已不再发该事件
3. 删除时同步删 reducer case
## Orchestrator plan review events

Plan review adds two dispatch events before the existing `dispatch.plan` execution event:

```typescript
| { type: 'dispatch.plan.pending', pendingPlan: PendingDispatchPlan }
| { type: 'dispatch.plan.resolved', pendingId: string, runId: string, approved: boolean }
```

`dispatch.plan.pending` means AgentRunner has compiled and validated a plan, registered it in the in-memory pending plan queue, and is waiting for user action. `dispatch.plan.resolved` removes that pending review from the UI. The existing `dispatch.plan` event remains the signal that an approved compiled plan is now executing.

These events are pass-through and are not persisted. The pending queue is recoverable through `GET /api/conversations/:id/pending-dispatch-plans` while the server process is alive.


## Spec 19 控制与耗时工具

`RunState` 新增 `stopping`、`paused`；`RunStopReason` 新增 `paused`、`rolled_back`。暂停先发布 `run.end(status='aborted', stopReason='paused')`，再发布 `run.state(state='paused')`，关闭当前执行切片但保留恢复入口。`run.state.canRollback` 同步编辑/重生成回滚入口。

`tool.output.delta` 仅用于实时终端，按 100ms 合并，客户端每条流最多保留 32KB / 256 行；对应 `tool.result` 持久化尾部输出、耗时、logId 与中断动作，完成后清除实时缓存。完整日志经会话归属验证的 REST 端点读取，单文件最多 5MB。`background_task.updated` 按任务 ID 幂等更新，快照的 `backgroundTasks` 供断线后重建。`conversation.updated` 更新本地自动生成的标题。回滚使用既有 `message.removed`、`message.added`、`artifact.create` 恢复各客户端。

AgentHub 托管工具将供应商调用 ID 规范化为全局唯一 `call_<nanoid>` 并在执行前写入检查点，工具事件、模型历史、日志和后台移交统一引用该 ID，避免供应商重复 ID 导致跨会话日志覆盖。

运行快照还包含 `toolOutputs: Record<callId, LiveToolOutput>`，从当前托管命令恢复有界尾窗；刷新或 WebSocket 重同步后，仍在执行的终端可立即显示已取得的日志。

## 子任务提问联动

异步子任务发布 `ask_user.pending` 后，父队列按 child-question:<pendingId> 去重。代答成功发布 ask_user.resolved，包含 pendingId、answered=true、answeredBy="agent" 和 answeredByRunId。人工回答保留原有结构。已解决或终止时撤回仍在 queued、paused 的通知并发布 run.queue.updated。
