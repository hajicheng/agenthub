'use client'

import { enableMapSet } from 'immer'
import { create } from 'zustand'
import { immer } from 'zustand/middleware/immer'

import type { AgentRunRow, AgentRow, ArtifactRow, AttachmentRow, BotRecord, ConversationWithMeta, MessageRow } from '@/db/schema'
import type { RuntimeSnapshot } from '@/lib/api'
import type {
  DispatchPlanItem,
  BackgroundTaskRecord,
  LiveToolOutput,
  DispatchTaskStatus,
  GuardrailKind,
  MessagePart,
  PendingBashCommand,
  PendingDispatchPlan,
  PendingQuestion,
  PendingToolApproval,
  PendingWrite,
  QueuedRunInput,
  StreamEvent,
} from '@/shared/types'

enableMapSet()

export type SidebarMode = 'bots' | 'conversations' | 'artifacts' | 'agents' | 'orchestration' | 'skills' | 'analytics'

export interface DispatchState {
  conversationId: string
  childRunId?: string
  children?: Record<string, { runId?: string; error?: string }>
  error?: string
  runId: string                                    // Orchestrator 的 runId
  messageId: string                                // 触发 plan 的 Orchestrator message id
  plan: DispatchPlanItem[]
  taskStatus: Record<string, DispatchTaskStatus>
  reviewStatus?: 'pending' | 'approved' | 'rejected' | 'revision_requested'
  pendingPlanId?: string
}

interface AppState {
  workflowRuns: Record<string, Extract<StreamEvent, { type: 'workflow.run.updated' }>>
  // ─── 实体 ──────────────────────────────────────────
  conversations: Record<string, ConversationWithMeta>
  bots: Record<string, BotRecord>
  lastBotChatByBotId: Record<string, string>
  agents: Record<string, AgentRow>
  providerIcons: Record<string, string | undefined>
  messages: Record<string, MessageRow>
  artifacts: Record<string, ArtifactRow>

  // ─── 关系（按 conversationId 分桶）───────────────
  messageIdsByConv: Record<string, string[]>
  runsByConv: Record<string, Record<string, AgentRunRow>>
  liveToolOutputByCallId: Record<string, LiveToolOutput>
  backgroundTasksByConv: Record<string, BackgroundTaskRecord[]>
  runtimeQueueByConv: Record<string, QueuedRunInput[]>
  runtimeApprovalsByConv: Record<string, PendingToolApproval[]>
  guardrailsByConv: Record<string, Array<{ runId: string; kind: GuardrailKind; detail?: string }>>

  // Orchestrator 的调度状态，按 Orchestrator runId 索引
  dispatches: Record<string, DispatchState>

  // ─── 当前会话 ──────────────────────────────────────
  activeConversationId: string | null

  // ─── 产物预览 ──────────────────────────────────────
  previewArtifactId: string | null

  // ─── 右侧文件浏览器面板（与 artifact preview 互斥）─
  fileExplorerOpen: boolean

  // ─── 中间 tab 容器：每个会话的「对话 + 打开的文件 tab」状态 ─
  // tab id: 'chat' 表示主对话；其它是相对 workspace 的文件路径
  openFilesByConv: Record<string, string[]>      // 文件路径列表（按打开顺序）
  activeTabByConv: Record<string, string>        // 当前 tab id

  // ─── 引用回复目标（按 conversationId 分桶）───────
  replyTargetByConv: Record<string, string | null>

  // ─── 选区改写：等待注入到 MessageInput 的引用块（全局，不分会话） ─
  pendingQuoteForInput: {
    text: string
    sourceLabel: string
    /** 选区意图：'ask' 来自聊天消息（就这段提问），'rewrite' 来自 artifact/文件（默认） */
    kind?: 'rewrite' | 'ask'
    /** 可选：选区来自哪个 artifact，方便 agent 用 read_artifact 拿完整上下文 */
    artifactId?: string
    /** 可选：选区来自哪个文件路径 */
    filePath?: string
  } | null

  // ─── 待发送的附件（按 conversationId 分桶）。文件库和 MessageInput 共享。
  pendingAttachmentsByConv: Record<string, AttachmentRow[]>

  // ─── Agent fs_write 审批等待队列（按 conversationId 分桶）─
  pendingWritesByConv: Record<string, PendingWrite[]>

  // ─── Agent bash 关键命令审批等待队列（按 conversationId 分桶）─
  pendingBashCommandsByConv: Record<string, PendingBashCommand[]>

  // ─── Agent ask_user 结构化问答等待队列（按 conversationId 分桶）─
  agentAnswerByConv: Record<string, string>
  pendingQuestionsByConv: Record<string, PendingQuestion[]>

  // ─── 未读计数（流式响应到达时，非 active 会话 +1；切到该会话清零）
  unreadByConv: Record<string, number>

  // ─── 每会话消息 usage 变更版本（避免 UsageBadge 订阅整张 messages 表而在每个 delta 重算）
  usageVersionByConv: Record<string, number>

  // ─── 侧边栏导航模式 ──
  sidebarMode: SidebarMode
  lastChat: Partial<Record<'conversations' | 'bots', string>>

  // ─── 桌面端中栏收起状态 ──
  sidebarCollapsed: boolean

  // ─── 移动端 sidebar 抽屉开关 ──
  mobileSidebarOpen: boolean

  // ─── 流连接状态 ────────────────────────────────────
  streamConnected: boolean

  // ─── actions ───────────────────────────────────────
  setStreamConnected(connected: boolean): void
  setSidebarMode(mode: SidebarMode): void
  setSidebarCollapsed(collapsed: boolean): void
  /** SSE 补发失败（服务端重启 / 缺口超出缓冲）后丢弃可能过期的派生状态，由 StreamProvider 重拉快照 */
  resetForStreamResync(): void

  setConversations(list: ConversationWithMeta[]): void
  setBots(list: BotRecord[]): void
  upsertBot(bot: BotRecord): void
  setRuntimeSnapshot(conversationId: string, snapshot: RuntimeSnapshot): void
  upsertConversation(conv: ConversationWithMeta): void
  removeConversation(id: string): void

  setAgents(list: AgentRow[]): void
  upsertAgent(agent: AgentRow): void
  removeAgent(agentId: string): void

  setMessagesForConversation(conversationId: string, list: MessageRow[]): void
  /** 单条 message upsert（编辑后重发场景：服务端写完 user message，前端要自己塞进 store）。 */
  upsertMessage(message: MessageRow): void
  setActiveConversation(id: string | null): void

  setMobileSidebarOpen(open: boolean): void

  openArtifactPreview(artifactId: string): void
  closeArtifactPreview(): void
  upsertArtifact(artifact: ArtifactRow): void
  removeArtifact(artifactId: string): void
  removeArtifacts(artifactIds: string[]): void

  setFileExplorerOpen(open: boolean): void
  openFile(conversationId: string, path: string): void
  closeFile(conversationId: string, path: string): void
  setActiveTab(conversationId: string, tab: string): void

  setReplyTarget(conversationId: string, messageId: string | null): void

  setPendingQuote(quote: AppState['pendingQuoteForInput']): void

  setBookmarkedMessageIds(conversationId: string, ids: string[]): void

  setPinnedMessageIds(conversationId: string, ids: string[]): void

  /** 批量删除消息（撤回 / 编辑场景）。同时清理 messageIdsByConv 对应桶 + replyTarget。 */
  removeMessages(conversationId: string, messageIds: string[]): void
  clearConversationHistory(conversationId: string, conversation: ConversationWithMeta): void

  addPendingAttachment(conversationId: string, attachment: AttachmentRow): void
  removePendingAttachment(conversationId: string, attachmentId: string): void
  clearPendingAttachments(conversationId: string): void

  setPendingWritesForConversation(conversationId: string, list: PendingWrite[]): void

  setPendingBashCommandsForConversation(
    conversationId: string,
    list: PendingBashCommand[],
  ): void

  setPendingQuestionsForConversation(conversationId: string, list: PendingQuestion[]): void

  setPendingDispatchPlansForConversation(
    conversationId: string,
    list: PendingDispatchPlan[],
  ): void

  /** 高亮指定消息 1.5 秒（点击「引用」预览时的跳转反馈） */
  highlightedMessageId: string | null
  highlightMessage(messageId: string): void

  addLocalUserMessage(args: {
    tempId: string
    conversationId: string
    content: string
    parentMessageId?: string | null
    attachments?: AttachmentRow[]
    mentionedAgentIds?: string[]
  }): void
  replaceLocalMessageId(tempId: string, realId: string): void

  applyEvent(event: StreamEvent): void
  applyEvents(events: StreamEvent[]): void
}

export const useAppStore = create<AppState>()(
  immer((set) => ({
    conversations: {},
    bots: {},
    lastBotChatByBotId: {},
    agents: {},
    providerIcons: {},
    messages: {},
    artifacts: {},
    messageIdsByConv: {},
    runsByConv: {},
    liveToolOutputByCallId: {},
    backgroundTasksByConv: {},
    dispatches: {},
    activeConversationId: null,
    previewArtifactId: null,
    fileExplorerOpen: false,
    openFilesByConv: {},
    activeTabByConv: {},
    replyTargetByConv: {},
    pendingAttachmentsByConv: {},
    pendingWritesByConv: {},
    pendingBashCommandsByConv: {},
    agentAnswerByConv: {},
    pendingQuestionsByConv: {},
    runtimeQueueByConv: {},
    runtimeApprovalsByConv: {},
    guardrailsByConv: {},
    unreadByConv: {},
    usageVersionByConv: {},
    sidebarMode: 'conversations',
    lastChat: {},
    sidebarCollapsed: false,
    mobileSidebarOpen: false,
    pendingQuoteForInput: null,
    highlightedMessageId: null,
    streamConnected: false,
    workflowRuns: {},

    setStreamConnected: (connected) =>
      set((s) => {
        s.streamConnected = connected
      }),

    setSidebarMode: (mode) =>
      set((s) => {
        const current = s.activeConversationId ? s.conversations[s.activeConversationId] : null
        if (current) s.lastChat[current.isBot ? 'bots' : 'conversations'] = current.id
        if (mode === 'bots' || mode === 'conversations') {
          const previous = s.lastChat[mode]
          const match = previous && s.conversations[previous]
          const next = match && !match.archived ? match : Object.values(s.conversations)
            .filter((c) => !!c.isBot === (mode === 'bots') && !c.archived)
            .sort((a, b) => b.updatedAt - a.updatedAt)[0]
          s.activeConversationId = next?.id ?? null
          if (next) delete s.unreadByConv[next.id]
        }
        s.sidebarMode = mode
      }),

    setSidebarCollapsed: (collapsed) =>
      set((s) => {
        s.sidebarCollapsed = collapsed
      }),

    resetForStreamResync: () =>
      set((s) => {
        s.workflowRuns = {}
        // 非当前会话直接丢缓存，打开时按快照重新加载；当前会话由 StreamProvider 立即重拉
        for (const convId of Object.keys(s.messageIdsByConv)) {
          if (convId === s.activeConversationId) continue
          for (const mid of s.messageIdsByConv[convId]) delete s.messages[mid]
          delete s.messageIdsByConv[convId]
          delete s.pendingWritesByConv[convId]
          delete s.pendingBashCommandsByConv[convId]
          delete s.pendingQuestionsByConv[convId]
          bumpUsageVersion(s, convId)
        }
        s.runtimeQueueByConv = {}
        s.runtimeApprovalsByConv = {}
        s.guardrailsByConv = {}
        s.liveToolOutputByCallId = {}
        s.backgroundTasksByConv = {}
        for (const runs of Object.values(s.runsByConv)) {
          for (const runId of Object.keys(runs)) {
            if (runs[runId].status === 'running') delete runs[runId]
          }
        }
      }),

    setRuntimeSnapshot: (conversationId, snapshot) =>
      set((s) => {
        s.runsByConv[conversationId] = Object.fromEntries(snapshot.runs.map((run) => [run.id, run]))
        s.runtimeQueueByConv[conversationId] = snapshot.items
        s.runtimeApprovalsByConv[conversationId] = snapshot.approvals
        s.backgroundTasksByConv[conversationId] = snapshot.backgroundTasks ?? []
        for (const [callId, output] of Object.entries(s.liveToolOutputByCallId)) {
          if (output.conversationId === conversationId) delete s.liveToolOutputByCallId[callId]
        }
        Object.assign(s.liveToolOutputByCallId, snapshot.toolOutputs ?? {})
      }),

    setConversations: (list) =>
      set((s) => {
        s.conversations = {}
        for (const c of list) s.conversations[c.id] = c
      }),

    setBots: (list) =>
      set((s) => {
        s.bots = {}
        for (const b of list) s.bots[b.id] = b
      }),

    upsertBot: (bot) =>
      set((s) => {
        s.bots[bot.id] = bot
      }),

    upsertConversation: (conv) =>
      set((s) => {
        const previous = s.conversations[conv.id]
        if (previous && previous.workspaceBoundPath !== conv.workspaceBoundPath) {
          delete s.openFilesByConv[conv.id]
          s.activeTabByConv[conv.id] = 'chat'
        }
        s.conversations[conv.id] = conv
      }),

    removeConversation: (id) =>
      set((s) => {
        delete s.conversations[id]
        // 清理该会话所有消息
        const msgIds = s.messageIdsByConv[id] ?? []
        for (const mid of msgIds) delete s.messages[mid]
        delete s.messageIdsByConv[id]
        delete s.runsByConv[id]
        delete s.backgroundTasksByConv[id]
        for (const [callId, output] of Object.entries(s.liveToolOutputByCallId)) {
          if (output.conversationId === id) delete s.liveToolOutputByCallId[callId]
        }
        delete s.pendingWritesByConv[id]
        delete s.pendingBashCommandsByConv[id]
        delete s.pendingQuestionsByConv[id]
        delete s.runtimeQueueByConv[id]
        delete s.runtimeApprovalsByConv[id]
        delete s.guardrailsByConv[id]
        for (const [key, dispatch] of Object.entries(s.dispatches)) {
          if (dispatch.conversationId === id) delete s.dispatches[key]
        }
        if (s.activeConversationId === id) s.activeConversationId = null
      }),

    setAgents: (list) =>
      set((s) => {
        for (const a of list) s.agents[a.id] = a
      }),

    upsertAgent: (agent) =>
      set((s) => {
        s.agents[agent.id] = agent
      }),

    removeAgent: (agentId) =>
      set((s) => {
        delete s.agents[agentId]
      }),

    setMessagesForConversation: (conversationId, list) =>
      set((s) => {
        let usageChanged = false
        const nextIds = list.map((m) => m.id)
        if (!areStringArraysEqual(s.messageIdsByConv[conversationId], nextIds)) {
          s.messageIdsByConv[conversationId] = nextIds
          usageChanged = true
        }
        for (const m of list) {
          const existing = s.messages[m.id]
          if (!existing || !areMessagesEquivalent(existing, m)) {
            if (!existing || !areMessageUsageEqual(existing.usage, m.usage)) usageChanged = true
            s.messages[m.id] = m
          }
          attachDispatchToMessageForRun(s.dispatches, m.runId, m.id)
        }
        if (usageChanged) bumpUsageVersion(s, conversationId)
      }),

    upsertMessage: (message) =>
      set((s) => {
        const existing = s.messages[message.id]
        s.messages[message.id] = message
        const bucket = (s.messageIdsByConv[message.conversationId] ??= [])
        if (!bucket.includes(message.id)) bucket.push(message.id)
        attachDispatchToMessageForRun(s.dispatches, message.runId, message.id)
        if (!existing || !areMessageUsageEqual(existing.usage, message.usage)) {
          bumpUsageVersion(s, message.conversationId)
        }
      }),

    setActiveConversation: (id) =>
      set((s) => {
        if (id && s.conversations[id] && (s.sidebarMode === 'conversations' || s.sidebarMode === 'bots')) {
          s.sidebarMode = s.conversations[id].isBot ? 'bots' : 'conversations'
        }
        if (id && s.conversations[id]?.botId) {
          s.lastBotChatByBotId[s.conversations[id].botId!] = id
        }
        s.activeConversationId = id
        // 切到该会话即视为已读
        if (id) delete s.unreadByConv[id]
        // 切会话时自动收起移动 sidebar
        if (id) s.mobileSidebarOpen = false
      }),

    setMobileSidebarOpen: (open) =>
      set((s) => {
        s.mobileSidebarOpen = open
      }),

    setPendingQuote: (quote) =>
      set((s) => {
        s.pendingQuoteForInput = quote
      }),

    openArtifactPreview: (artifactId) =>
      set((s) => {
        s.previewArtifactId = artifactId
        s.fileExplorerOpen = false // 与文件浏览器互斥
      }),

    closeArtifactPreview: () =>
      set((s) => {
        s.previewArtifactId = null
      }),

    setFileExplorerOpen: (open) =>
      set((s) => {
        s.fileExplorerOpen = open
        if (open) s.previewArtifactId = null // 与 artifact preview 互斥
      }),

    openFile: (conversationId, filePath) =>
      set((s) => {
        const list = s.openFilesByConv[conversationId] ?? []
        if (!list.includes(filePath)) {
          s.openFilesByConv[conversationId] = [...list, filePath]
        }
        s.activeTabByConv[conversationId] = filePath
      }),

    closeFile: (conversationId, filePath) =>
      set((s) => {
        const list = s.openFilesByConv[conversationId]
        if (!list) return
        const next = list.filter((p) => p !== filePath)
        if (next.length === 0) {
          delete s.openFilesByConv[conversationId]
        } else {
          s.openFilesByConv[conversationId] = next
        }
        // 若关掉的是当前 active，切回 chat
        if (s.activeTabByConv[conversationId] === filePath) {
          s.activeTabByConv[conversationId] = 'chat'
        }
      }),

    setActiveTab: (conversationId, tab) =>
      set((s) => {
        s.activeTabByConv[conversationId] = tab
      }),

    upsertArtifact: (artifact) =>
      set((s) => {
        s.artifacts[artifact.id] = artifact
      }),

    removeArtifact: (artifactId) =>
      set((s) => {
        delete s.artifacts[artifactId]
        if (s.previewArtifactId === artifactId) s.previewArtifactId = null
      }),

    removeArtifacts: (artifactIds) =>
      set((s) => {
        for (const id of artifactIds) {
          delete s.artifacts[id]
          if (s.previewArtifactId === id) s.previewArtifactId = null
        }
      }),

    removeMessages: (conversationId, messageIds) =>
      set((s) => {
        const toRemove = new Set(messageIds)
        for (const id of toRemove) delete s.messages[id]

        const bucket = s.messageIdsByConv[conversationId]
        if (bucket) {
          s.messageIdsByConv[conversationId] = bucket.filter((id) => !toRemove.has(id))
        }

        // 清理可能指向被删消息的 replyTarget
        const replyId = s.replyTargetByConv[conversationId]
        if (replyId && toRemove.has(replyId)) {
          delete s.replyTargetByConv[conversationId]
        }
        if (messageIds.length > 0) bumpUsageVersion(s, conversationId)
      }),

    clearConversationHistory: (conversationId, conversation) =>
      set((s) => {
        const messageIds = new Set(s.messageIdsByConv[conversationId] ?? [])
        for (const id of messageIds) delete s.messages[id]
        s.messageIdsByConv[conversationId] = []

        for (const [key, dispatch] of Object.entries(s.dispatches)) {
          if (dispatch.conversationId === conversationId) delete s.dispatches[key]
        }

        delete s.runsByConv[conversationId]
        delete s.replyTargetByConv[conversationId]
        delete s.pendingWritesByConv[conversationId]
        delete s.pendingBashCommandsByConv[conversationId]
        delete s.pendingQuestionsByConv[conversationId]
        delete s.runtimeQueueByConv[conversationId]
        delete s.runtimeApprovalsByConv[conversationId]
        delete s.guardrailsByConv[conversationId]
        delete s.unreadByConv[conversationId]
        bumpUsageVersion(s, conversationId)
        if (s.highlightedMessageId && messageIds.has(s.highlightedMessageId)) {
          s.highlightedMessageId = null
        }
        s.conversations[conversationId] = conversation
      }),

    setReplyTarget: (conversationId, messageId) =>
      set((s) => {
        if (messageId) s.replyTargetByConv[conversationId] = messageId
        else delete s.replyTargetByConv[conversationId]
      }),

    setBookmarkedMessageIds: (conversationId, ids) =>
      set((s) => {
        const conv = s.conversations[conversationId]
        if (conv) conv.bookmarkedMessageIds = ids
      }),

    setPinnedMessageIds: (conversationId, ids) =>
      set((s) => {
        const conv = s.conversations[conversationId]
        if (conv) conv.pinnedMessageIds = ids
      }),

    addPendingAttachment: (conversationId, attachment) =>
      set((s) => {
        const list = s.pendingAttachmentsByConv[conversationId] ?? []
        if (list.some((a) => a.id === attachment.id)) return
        s.pendingAttachmentsByConv[conversationId] = [...list, attachment]
      }),

    removePendingAttachment: (conversationId, attachmentId) =>
      set((s) => {
        const list = s.pendingAttachmentsByConv[conversationId]
        if (!list) return
        const next = list.filter((a) => a.id !== attachmentId)
        if (next.length === 0) delete s.pendingAttachmentsByConv[conversationId]
        else s.pendingAttachmentsByConv[conversationId] = next
      }),

    clearPendingAttachments: (conversationId) =>
      set((s) => {
        delete s.pendingAttachmentsByConv[conversationId]
      }),

    setPendingWritesForConversation: (conversationId, list) =>
      set((s) => {
        if (list.length === 0) delete s.pendingWritesByConv[conversationId]
        else s.pendingWritesByConv[conversationId] = list
      }),

    setPendingBashCommandsForConversation: (conversationId, list) =>
      set((s) => {
        if (list.length === 0) delete s.pendingBashCommandsByConv[conversationId]
        else s.pendingBashCommandsByConv[conversationId] = list
      }),

    setPendingQuestionsForConversation: (conversationId, list) =>
      set((s) => {
        if (list.length === 0) delete s.pendingQuestionsByConv[conversationId]
        else s.pendingQuestionsByConv[conversationId] = list
      }),

    setPendingDispatchPlansForConversation: (conversationId, list) =>
      set((s) => {
        for (const pending of list) {
          if (pending.conversationId !== conversationId) continue
          const status: DispatchState['taskStatus'] = {}
          for (const task of pending.plan) status[task.id] = 'pending'
          const key = pending.messageId ?? pending.runId
          const existing = s.dispatches[key]
          s.dispatches[key] = {
            runId: pending.runId,
            conversationId: pending.conversationId,
            messageId:
              pending.messageId ?? (existing?.messageId ||
                findLatestAgentMessageIdForRun(s.messages, pending.runId)),
            plan: pending.plan,
            taskStatus: status,
            reviewStatus: 'pending',
            pendingPlanId: pending.id,
          }
        }
      }),

    highlightMessage: (messageId) => {
      set((s) => {
        s.highlightedMessageId = messageId
      })
      setTimeout(() => {
        // 仅在仍是同一目标时清除（避免连续点击的竞态）
        const current = useAppStore.getState().highlightedMessageId
        if (current === messageId) {
          useAppStore.setState((s) => {
            s.highlightedMessageId = null
          })
        }
      }, 2000)
    },

    addLocalUserMessage: ({ tempId, conversationId, content, parentMessageId, attachments, mentionedAgentIds }) =>
      set((s) => {
        const parts: MessagePart[] = []
        if (content) parts.push({ type: 'text', content })
        for (const a of attachments ?? []) {
          parts.push(
            a.kind === 'image'
              ? {
                  type: 'image_attachment',
                  attachmentId: a.id,
                  fileName: a.fileName,
                  size: a.size,
                  mimeType: a.mimeType,
                }
              : {
                  type: 'file_attachment',
                  attachmentId: a.id,
                  fileName: a.fileName,
                  size: a.size,
                  mimeType: a.mimeType,
                },
          )
        }
        s.messages[tempId] = {
          id: tempId,
          conversationId,
          role: 'user',
          agentId: null,
          parts,
          status: 'complete',
          parentMessageId: parentMessageId ?? null,
          mentionedAgentIds: mentionedAgentIds ?? [],
          runId: null,
          usage: null,
          createdAt: Date.now(),
        }
        s.messageIdsByConv[conversationId] ??= []
        s.messageIdsByConv[conversationId].push(tempId)
      }),

    replaceLocalMessageId: (tempId, realId) =>
      set((s) => {
        const msg = s.messages[tempId]
        if (!msg) return
        // realId 可能已被 message.added（SSE 早于 POST 返回）抢先插入：别覆盖权威行，也别在桶里留重复
        if (!s.messages[realId]) s.messages[realId] = { ...msg, id: realId }
        delete s.messages[tempId]
        for (const convId in s.messageIdsByConv) {
          const arr = s.messageIdsByConv[convId]
          const idx = arr.indexOf(tempId)
          if (idx < 0) continue
          if (arr.includes(realId)) arr.splice(idx, 1)
          else arr[idx] = realId
        }
      }),

    applyEvent: (event) => {
      if (event.type === 'heartbeat') return
      set((s) => {
        applyEventDraft(s, event)
      })
    },

    applyEvents: (events) => {
      if (events.length === 0) return
      let hasWork = false
      for (const e of events) {
        if (e.type !== 'heartbeat') {
          hasWork = true
          break
        }
      }
      if (!hasWork) return
      set((s) => {
        for (const event of events) {
          applyEventDraft(s, event)
        }
      })
    },
  })),
)

function boundedToolTail(text: string): string {
  const bytes = new TextEncoder().encode(text)
  const tail = bytes.length > 32768 ? new TextDecoder().decode(bytes.slice(-32768)) : text
  return tail.split('\n').slice(-256).join('\n')
}

function bumpUsageVersion(s: AppState, conversationId: string): void {
  s.usageVersionByConv ??= {}
  s.usageVersionByConv[conversationId] = (s.usageVersionByConv[conversationId] ?? 0) + 1
}

function applyEventDraft(s: AppState, event: StreamEvent): void {
        switch (event.type) {
          case 'heartbeat':
            return

          case 'workflow.run.updated': {
            const old = s.workflowRuns[event.runId]
            if (!old || old.updatedAt <= event.updatedAt) s.workflowRuns[event.runId] = event
            break
          }
          case 'conversation.updated': {
            const conversation = s.conversations[event.conversationId]
            if (conversation && event.title !== undefined) conversation.title = event.title
            if (conversation && event.workflowId !== undefined) conversation.workflowId = event.workflowId
            return
          }

          case 'background_task.updated': {
            const tasks = s.backgroundTasksByConv[event.conversationId] ?? []
            const previous = tasks.find((task) => task.id === event.task.id)
            if (previous && previous.updatedAt > event.task.updatedAt) return
            s.backgroundTasksByConv[event.conversationId] = [event.task, ...tasks.filter((task) => task.id !== event.task.id)]
              .sort((a, b) => b.createdAt - a.createdAt).slice(0, 100)
            return
          }

          case 'tool.output.delta': {
            const output = s.liveToolOutputByCallId[event.callId] ?? {
              conversationId: event.conversationId, runId: event.runId, messageId: event.messageId,
              stdout: '', stderr: '', elapsedMs: 0,
            }
            output[event.stream] = boundedToolTail(output[event.stream] + event.chunk)
            output.elapsedMs = event.elapsedMs
            output.truncated = output.truncated || event.truncated
            s.liveToolOutputByCallId[event.callId] = output
            return
          }

          case 'run.start': {
            s.runsByConv[event.conversationId] ??= {}
            const previous = s.runsByConv[event.conversationId][event.runId]
            s.runsByConv[event.conversationId][event.runId] = {
              id: event.runId,
              conversationId: event.conversationId,
              agentId: event.agentId,
              triggerMessageId: event.triggerMessageId,
              status: 'running',
              state: 'running',
              error: null,
              parentRunId: event.parentRunId ?? null,
              workflowNodeRunId: event.workflowNodeRunId ?? null,
              usage: previous?.usage ?? null,
              startedAt: previous?.startedAt ?? event.timestamp,
              finishedAt: null,
            }
            return
          }

          case 'run.end': {
            for (const [callId, output] of Object.entries(s.liveToolOutputByCallId)) {
              if (output.runId !== event.runId) continue
              const message = s.messages[output.messageId]
              if (message && !message.parts.some((part) => part.type === 'tool_result' && part.callId === callId)) {
                message.parts.push({ type: 'tool_result', callId, isError: true,
                  result: { stdout: output.stdout, stderr: output.stderr, elapsedMs: output.elapsedMs,
                    logId: callId, aborted: true, action: event.stopReason === 'paused' ? 'pause' : 'abort' } })
              }
              delete s.liveToolOutputByCallId[callId]
            }
            const run = s.runsByConv[event.conversationId]?.[event.runId]
            if (run) {
              run.status = event.status
              run.finishedAt = event.timestamp
              run.error = event.error ?? null
              run.state = event.stopReason === 'paused' ? 'paused' : event.status
              run.phase = null
              run.stopReason = event.stopReason
              run.resumable = event.stopReason === 'paused' || (event.status === 'interrupted' && event.stopReason !== 'restart_limit')
              if (event.stopReason === 'paused') run.pausedAt = event.timestamp
            }
            if (event.status === 'failed' || event.status === 'aborted') {
              closeUnresolvedToolCallsForRun(
                s.messages,
                event.conversationId,
                event.runId,
                event.status,
                event.error,
              )
            }
            return
          }

          case 'run.output_submitted': {
            const run = s.runsByConv[event.conversationId]?.[event.runId]
            if (run) run.hasStructuredOutput = true
            return
          }

          case 'run.state': {
            const run = s.runsByConv[event.conversationId]?.[event.runId]
            if (run) {
              run.state = event.state
              if (event.canRollback !== undefined) run.canRollback = event.canRollback
              if (event.state === 'paused') { run.resumable = true; run.status = 'aborted' }
              if (event.phase !== undefined) run.phase = event.phase
              if (event.wakeAt !== undefined || event.state === 'running') run.wakeAt = event.wakeAt
              if (event.restartCount !== undefined) run.restartCount = event.restartCount
              if (event.state === 'sleeping' || event.state === 'resuming' || event.state === 'running') {
                run.status = 'running'
                run.resumable = false
              }
            }
            return
          }

          case 'run.queue.updated':
            s.runtimeQueueByConv[event.conversationId] = event.items
            return

          case 'run.guardrail': {
            const notices = s.guardrailsByConv[event.conversationId] ?? []
            if (!notices.some((notice) => notice.runId === event.runId && notice.kind === event.kind)) {
              s.guardrailsByConv[event.conversationId] = [
                ...notices.slice(-4),
                { runId: event.runId, kind: event.kind, detail: event.detail },
              ]
            }
            return
          }

          case 'tool.approval.pending': {
            const pending = s.runtimeApprovalsByConv[event.conversationId] ?? []
            if (!pending.some((approval) => approval.id === event.approval.id)) {
              s.runtimeApprovalsByConv[event.conversationId] = [...pending, event.approval]
            }
            return
          }

          case 'tool.approval.resolved':
            s.runtimeApprovalsByConv[event.conversationId] = (s.runtimeApprovalsByConv[event.conversationId] ?? [])
              .filter((approval) => approval.id !== event.approvalId)
            return

          case 'run.usage': {
            const run = s.runsByConv[event.conversationId]?.[event.runId]
            if (run) run.usage = event.usage
            return
          }

          case 'message.usage': {
            const msg = s.messages[event.messageId]
            if (msg) {
              msg.usage = event.usage
              bumpUsageVersion(s, event.conversationId)
            }
            return
          }

          case 'message.start': {
            // 新 agent 消息（DB 端也插入了同 id 的行，前端再次接到是 idempotent）
            s.messages[event.messageId] = {
              id: event.messageId,
              conversationId: event.conversationId,
              role: 'agent',
              agentId: event.agentId,
              botId: event.botId,
              botName: event.botName,
              parts: [],
              status: 'streaming',
              parentMessageId: null,
              mentionedAgentIds: [],
              runId: event.runId,
              parentRunId: event.parentRunId,
              usage: null,
              createdAt: event.timestamp,
            }
            s.messageIdsByConv[event.conversationId] ??= []
            if (!s.messageIdsByConv[event.conversationId].includes(event.messageId)) {
              s.messageIdsByConv[event.conversationId].push(event.messageId)
            }
            attachDispatchToMessageForRun(s.dispatches, event.runId, event.messageId)
            // 未读 +1 不在 message.start 触发：claude-code-adapter 整个 run 只发一次 message.start
            // 且发生时用户通常仍在该会话（被 activeConversationId === conv 抑制），导致后续切走再也不计未读。
            // 改在 message.end 触发，两个 adapter 都能可靠 +1，且每个 msg 仅 +1 一次。
            return
          }

          case 'message.end': {
            const msg = s.messages[event.messageId]
            if (msg) msg.status = 'complete'
            // agent 消息完成时 +1 未读；用户当前在该会话则不计入。
            if (s.activeConversationId !== event.conversationId) {
              s.unreadByConv[event.conversationId] =
                (s.unreadByConv[event.conversationId] ?? 0) + 1
            }
            return
          }

          case 'message.added': {
            // 其它客户端创建的用户消息（如手机端发、桌面端在看）。按 id 幂等 upsert：
            // 发送方自己已对账过同 id，这里无副作用；第二个客户端靠这条插入。
            s.messages[event.message.id] = event.message
            s.messageIdsByConv[event.message.conversationId] ??= []
            if (!s.messageIdsByConv[event.message.conversationId].includes(event.message.id)) {
              s.messageIdsByConv[event.message.conversationId].push(event.message.id)
            }
            if (event.message.usage) bumpUsageVersion(s, event.message.conversationId)
            return
          }

          case 'message.removed': {
            // 撤回 / 编辑 / 重新生成在别处删了消息（及其产物）。幂等移除：发起方已删过则无副作用。
            const toRemove = new Set(event.messageIds)
            for (const id of toRemove) delete s.messages[id]
            const bucket = s.messageIdsByConv[event.conversationId]
            if (bucket) {
              s.messageIdsByConv[event.conversationId] = bucket.filter((id) => !toRemove.has(id))
            }
            const replyId = s.replyTargetByConv[event.conversationId]
            if (replyId && toRemove.has(replyId)) delete s.replyTargetByConv[event.conversationId]
            for (const id of event.artifactIds) {
              delete s.artifacts[id]
              if (s.previewArtifactId === id) s.previewArtifactId = null
            }
            if (event.messageIds.length > 0) bumpUsageVersion(s, event.conversationId)
            return
          }

          case 'part.start': {
            const msg = s.messages[event.messageId]
            if (!msg) return
            msg.parts[event.partIndex] = event.part
            return
          }

          case 'part.delta': {
            const msg = s.messages[event.messageId]
            if (!msg) return
            const part = msg.parts[event.partIndex]
            if (!part) return
            if (event.delta.type === 'text.append' && part.type === 'text') {
              part.content += event.delta.text
            } else if (event.delta.type === 'thinking.append' && part.type === 'thinking') {
              part.content += event.delta.text
            } else if (event.delta.type === 'code.append' && part.type === 'code') {
              part.content += event.delta.text
            }
            return
          }

          case 'part.end':
            return

          case 'tool.call': {
            const msg = s.messages[event.messageId]
            if (!msg) return
            const existing = msg.parts.find((part) => part.type === 'tool_use' && part.callId === event.callId)
            if (existing?.type === 'tool_use') {
              existing.args = event.args
              return
            }
            msg.parts.push({
              type: 'tool_use',
              callId: event.callId,
              toolName: event.toolName,
              args: event.args,
            })
            return
          }

          case 'tool.result': {
            delete s.liveToolOutputByCallId[event.callId]
            const msg = s.messages[event.messageId]
            if (!msg) return
            const existing = msg.parts.find(
              (part) => part.type === 'tool_result' && part.callId === event.callId,
            )
            if (existing?.type === 'tool_result') {
              existing.result = event.result
              existing.isError = event.isError
              return
            }
            msg.parts.push({
              type: 'tool_result',
              callId: event.callId,
              result: event.result,
              isError: event.isError,
            })
            return
          }

          case 'artifact.create': {
            const a = event.artifact
            s.artifacts[a.id] = {
              ...a,
              parentArtifactId: a.parentArtifactId ?? null,
            }
            return
          }

          case 'artifact.update': {
            const art = s.artifacts[event.artifactId]
            if (!art) return
            art.content = { ...art.content, ...(event.patch as object) } as typeof art.content
            return
          }

          case 'dispatch.plan.pending': {
            const pending = event.pendingPlan
            if (pending.unified) return
            const taskStatus: DispatchState['taskStatus'] = {}
            for (const task of pending.plan) taskStatus[task.id] = 'pending'
            const key = pending.messageId ?? pending.runId
            s.dispatches[key] = {
              conversationId: event.conversationId,
              runId: pending.runId,
              messageId: pending.messageId ?? findLatestAgentMessageIdForRun(s.messages, pending.runId),
              plan: pending.plan,
              taskStatus,
              reviewStatus: 'pending',
              pendingPlanId: pending.id,
            }
            return
          }

          case 'dispatch.plan.resolved': {
            const dispatch = s.dispatches[event.messageId ?? event.runId]
            if (!dispatch || dispatch.pendingPlanId !== event.pendingId) return
            delete dispatch.pendingPlanId
            dispatch.reviewStatus = event.revising ? 'revision_requested' : event.approved ? 'approved' : 'rejected'
            return
          }

          case 'dispatch.plan': {
            const key = event.messageId ?? event.runId
            const existing = s.dispatches[key]
            if (event.messageId && existing?.reviewStatus === 'approved' && existing.runId === event.runId) {
              for (const task of event.plan) {
                if (existing.taskStatus[task.id]) continue
                existing.plan.push(task)
                existing.taskStatus[task.id] = 'pending'
              }
              return
            }
            const taskStatus: DispatchState['taskStatus'] = {}
            for (const task of event.plan) taskStatus[task.id] = 'pending'
            s.dispatches[key] = {
              conversationId: event.conversationId,
              runId: event.runId,
              messageId: event.messageId ?? (existing?.messageId ||
                findLatestAgentMessageIdForRun(s.messages, event.runId)),
              plan: event.plan,
              taskStatus,
              reviewStatus: 'approved',
            }
            return
          }

          case 'dispatch.start': {
            const dispatch = s.dispatches[event.messageId ?? event.parentRunId]
            if (!dispatch) return
            dispatch.children ??= {}
            dispatch.children[event.taskId] = { runId: event.childRunId }
            dispatch.taskStatus[event.taskId] = 'running'
            dispatch.childRunId = event.childRunId
            return
          }

          case 'dispatch.end': {
            const dispatch = s.dispatches[event.messageId ?? event.parentRunId]
            if (!dispatch) return
            dispatch.children ??= {}
            dispatch.children[event.taskId] = { runId: event.childRunId, error: event.error }
            dispatch.taskStatus[event.taskId] = event.status
            dispatch.childRunId = event.childRunId
            dispatch.error = event.error
            return
          }

          case 'fs_write.pending': {
            if (event.pendingWrite.unified) return
            const list = s.pendingWritesByConv[event.conversationId] ?? []
            if (list.some((p) => p.id === event.pendingWrite.id)) return
            s.pendingWritesByConv[event.conversationId] = [...list, event.pendingWrite]
            return
          }

          case 'fs_write.resolved': {
            const list = s.pendingWritesByConv[event.conversationId]
            if (!list) return
            const next = list.filter((p) => p.id !== event.pendingId)
            if (next.length === 0) delete s.pendingWritesByConv[event.conversationId]
            else s.pendingWritesByConv[event.conversationId] = next
            return
          }

          case 'bash_command.pending': {
            if (event.pendingCommand.unified) return
            const list = s.pendingBashCommandsByConv[event.conversationId] ?? []
            if (list.some((p) => p.id === event.pendingCommand.id)) return
            s.pendingBashCommandsByConv[event.conversationId] = [...list, event.pendingCommand]
            return
          }

          case 'bash_command.resolved': {
            const list = s.pendingBashCommandsByConv[event.conversationId]
            if (!list) return
            const next = list.filter((p) => p.id !== event.pendingId)
            if (next.length === 0) delete s.pendingBashCommandsByConv[event.conversationId]
            else s.pendingBashCommandsByConv[event.conversationId] = next
            return
          }

          case 'ask_user.pending': {
            const list = s.pendingQuestionsByConv[event.conversationId] ?? []
            if (list.some((q) => q.id === event.pendingQuestion.id)) return
            s.pendingQuestionsByConv[event.conversationId] = [...list, event.pendingQuestion]
            return
          }

          case 'ask_user.resolved': {
            if (event.answeredBy === 'agent') s.agentAnswerByConv[event.conversationId] = event.pendingId
            const list = s.pendingQuestionsByConv[event.conversationId]
            if (!list) return
            const next = list.filter((q) => q.id !== event.pendingId)
            if (next.length === 0) delete s.pendingQuestionsByConv[event.conversationId]
            else s.pendingQuestionsByConv[event.conversationId] = next
            return
          }

          default:
            return
        }
}

// ─── 派生 hooks ──────────────────────────────────────
// 用 useShallow 防止派生数组每次新引用导致无限渲染（Zustand 5 标准做法）。
import { useShallow } from 'zustand/react/shallow'
function findLatestAgentMessageIdForRun(
  messages: Record<string, MessageRow>,
  runId: string,
): string {
  let attachMsgId = ''
  let attachCreated = -1
  for (const message of Object.values(messages)) {
    if (
      message.runId === runId &&
      message.role === 'agent' &&
      message.createdAt > attachCreated
    ) {
      attachMsgId = message.id
      attachCreated = message.createdAt
    }
  }
  return attachMsgId
}

function attachDispatchToMessageForRun(
  dispatches: Record<string, DispatchState>,
  runId: string | null,
  messageId: string,
): void {
  if (!runId) return
  const dispatch = dispatches[runId]
  if (dispatch && !dispatch.messageId) dispatch.messageId = messageId
}

function closeUnresolvedToolCallsForRun(
  messages: Record<string, MessageRow>,
  conversationId: string,
  runId: string,
  status: 'failed' | 'aborted',
  error?: string,
): void {
  const result = buildUnresolvedToolResult(status, error)
  const messageStatus = status === 'aborted' ? 'aborted' : 'error'

  for (const message of Object.values(messages)) {
    if (message.conversationId !== conversationId || message.runId !== runId) continue
    if (message.status === 'streaming') message.status = messageStatus

    const completedCallIds = new Set<string>()
    for (const part of message.parts) {
      if (part.type === 'tool_result') completedCallIds.add(part.callId)
    }

    for (const part of message.parts) {
      if (part.type !== 'tool_use' || completedCallIds.has(part.callId)) continue
      message.parts.push({
        type: 'tool_result',
        callId: part.callId,
        result,
        isError: true,
      })
      completedCallIds.add(part.callId)
    }
  }
}

function buildUnresolvedToolResult(status: 'failed' | 'aborted', error?: string): string {
  if (status === 'aborted') return '工具调用未完成：本次运行已中止。'
  return error
    ? `工具调用未完成：本次运行失败。${error}`
    : '工具调用未完成：本次运行失败。'
}

function areMessagesEquivalent(a: MessageRow, b: MessageRow): boolean {
  if (a === b) return true
  return (
    a.id === b.id &&
    a.conversationId === b.conversationId &&
    a.role === b.role &&
    a.agentId === b.agentId &&
    a.status === b.status &&
    a.parentMessageId === b.parentMessageId &&
    a.runId === b.runId &&
    (a.parentRunId ?? null) === (b.parentRunId ?? null) &&
    a.createdAt === b.createdAt &&
    areStringArraysEqual(a.mentionedAgentIds, b.mentionedAgentIds) &&
    areMessageUsageEqual(a.usage, b.usage) &&
    areMessagePartsEqual(a.parts, b.parts)
  )
}

function areStringArraysEqual(a: readonly string[] | undefined, b: readonly string[]): boolean {
  if (!a || a.length !== b.length) return false
  for (let i = 0; i < a.length; i++) {
    if (a[i] !== b[i]) return false
  }
  return true
}

function areMessageUsageEqual(a: MessageRow['usage'], b: MessageRow['usage']): boolean {
  if (a === b) return true
  if (!a || !b) return a === b
  return (
    a.inputTokens === b.inputTokens &&
    a.outputTokens === b.outputTokens &&
    a.cacheReadTokens === b.cacheReadTokens
  )
}

function areMessagePartsEqual(a: readonly MessagePart[], b: readonly MessagePart[]): boolean {
  if (a === b) return true
  if (a.length !== b.length) return false
  for (let i = 0; i < a.length; i++) {
    if (!areMessagePartsEquivalent(a[i], b[i])) return false
  }
  return true
}

function areMessagePartsEquivalent(a: MessagePart, b: MessagePart): boolean {
  if (a === b) return true
  if (a.type !== b.type) return false
  switch (a.type) {
    case 'text':
      return b.type === 'text' && a.content === b.content
    case 'thinking':
      return b.type === 'thinking' && a.content === b.content
    case 'code':
      return b.type === 'code' && a.language === b.language && a.content === b.content
    case 'tool_use':
      return (
        b.type === 'tool_use' &&
        a.callId === b.callId &&
        a.toolName === b.toolName &&
        areUnknownValuesEquivalent(a.args, b.args)
      )
    case 'tool_result':
      return (
        b.type === 'tool_result' &&
        a.callId === b.callId &&
        a.isError === b.isError &&
        areUnknownValuesEquivalent(a.result, b.result)
      )
    case 'artifact_ref':
      return b.type === 'artifact_ref' && a.artifactId === b.artifactId
    case 'deploy_status':
      return (
        b.type === 'deploy_status' &&
        areUnknownValuesEquivalent(a.deployment, b.deployment)
      )
    case 'deploy_candidates':
      return (
        b.type === 'deploy_candidates' &&
        areUnknownValuesEquivalent(a.candidates, b.candidates)
      )
    case 'image_attachment':
    case 'file_attachment':
      return (
        (b.type === 'image_attachment' || b.type === 'file_attachment') &&
        a.type === b.type &&
        a.attachmentId === b.attachmentId &&
        a.fileName === b.fileName &&
        a.size === b.size &&
        a.mimeType === b.mimeType
      )
  }
}

function areUnknownValuesEquivalent(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true
  if (typeof a !== typeof b) return false
  if (a === null || b === null || typeof a !== 'object') return false
  try {
    return JSON.stringify(a) === JSON.stringify(b)
  } catch {
    return false
  }
}

import { useMemo } from 'react'

export const useMessagesForConversation = (conversationId: string) =>
  useAppStore(
    useShallow((s) =>
      (s.messageIdsByConv[conversationId] ?? []).map((id) => s.messages[id]).filter((message) => message && !message.parentRunId),
    ),
  )

/** 仅返回该会话的 user 消息，agent 流式 part.delta 不会触发 ConversationOutline 重渲染。 */
export const useUserMessagesForConversation = (conversationId: string) =>
  useAppStore(
    useShallow((s) =>
      (s.messageIdsByConv[conversationId] ?? [])
        .map((id) => s.messages[id])
        .filter((message) => message && message.role === 'user' && !message.parentRunId),
    ),
  )

export const useChildMessages = (conversationId: string, childRunId?: string) =>
  useAppStore(
    useShallow((s) =>
      childRunId
        ? (s.messageIdsByConv[conversationId] ?? [])
            .map((id) => s.messages[id])
            .filter((message) => message?.runId === childRunId)
        : [],
    ),
  )

/** 当前会话 pin 的消息（按 pinnedMessageIds 数组顺序，即用户 pin 的时间顺序）。 */
export const usePinnedMessagesForConversation = (conversationId: string) =>
  useAppStore(
    useShallow((s) => {
      const ids = s.conversations[conversationId]?.pinnedMessageIds ?? []
      return ids.map((id) => s.messages[id]).filter(Boolean)
    }),
  )

export const useActiveConversation = () =>
  useAppStore((s) => (s.activeConversationId ? s.conversations[s.activeConversationId] : null))

export const useConversationList = () =>
  useAppStore(
    useShallow((s) =>
      Object.values(s.conversations).sort((a, b) => {
        // 置顶在前：相互按 pinnedAt 倒序；未置顶按 updatedAt 倒序
        if (a.pinnedAt && !b.pinnedAt) return -1
        if (!a.pinnedAt && b.pinnedAt) return 1
        if (a.pinnedAt && b.pinnedAt) return b.pinnedAt - a.pinnedAt
        return b.updatedAt - a.updatedAt
      }),
    ),
  )

export const useAgentList = () => useAppStore(useShallow((s) => Object.values(s.agents)))

export const usePendingAttachments = (conversationId: string) =>
  useAppStore(useShallow((s) => s.pendingAttachmentsByConv[conversationId] ?? []))

/** 当前会话中正在跑的顶层 run（parentRunId 为空的，用于「中止」按钮）。 */
export const useTopLevelRunningRuns = (conversationId: string) =>
  useAppStore(
    useShallow((s) => {
      const runs = s.runsByConv[conversationId]
      if (!runs) return []
      return Object.values(runs)
        .filter((r) => r.status === 'running' && !r.parentRunId && !r.workflowNodeRunId)
        .sort((a, b) => a.startedAt - b.startedAt)
    }),
  )

/** 该会话是否有待审批的 Orchestrator 计划。返回 { planId, runId } 供对话式修改路由。 */
export const usePendingPlanReviewForConversation = (conversationId: string) =>
  useAppStore(useShallow((s) => selectPendingPlanReview(s, conversationId)))

export function selectPendingPlanReview(
  state: Pick<AppState, 'runtimeApprovalsByConv' | 'dispatches'>,
  conversationId: string,
): { planId: string; runId: string } | null {
  const pending = state.runtimeApprovalsByConv[conversationId]?.find((approval) => approval.toolName === 'delegate_task')
  if (pending) return { planId: pending.id, runId: pending.runId }
  for (const dispatch of Object.values(state.dispatches)) {
    if (dispatch.conversationId === conversationId && dispatch.reviewStatus === 'pending' && dispatch.pendingPlanId) {
      return { planId: dispatch.pendingPlanId, runId: dispatch.runId }
    }
  }
  return null
}

export function selectDispatchForMessage(
  state: Pick<AppState, 'dispatches'>,
  messageId: string,
): DispatchState | null {
  if (state.dispatches[messageId]) return state.dispatches[messageId]
  for (const id in state.dispatches) {
    const dispatch = state.dispatches[id]
    if (dispatch.messageId === messageId) return dispatch
  }
  return null
}

export const useDispatchForMessage = (messageId: string) =>
  useAppStore((s) => selectDispatchForMessage(s, messageId))

/** 返回该会话最后一条 user 消息的 id（用于撤回 / 编辑入口判断）。 */
export const useLatestUserMessageId = (conversationId: string): string | null =>
  useAppStore((s) => {
    const ids = s.messageIdsByConv[conversationId]
    if (!ids) return null
    for (let i = ids.length - 1; i >= 0; i--) {
      const m = s.messages[ids[i]]
      if (m && m.role === 'user') return m.id
    }
    return null
  })

/** 返回该会话最后一条 agent 消息的 id（用于「重新生成」入口判断）。 */
export const useLatestAgentMessageId = (conversationId: string): string | null =>
  useAppStore((s) => {
    const ids = s.messageIdsByConv[conversationId]
    if (!ids) return null
    for (let i = ids.length - 1; i >= 0; i--) {
      const m = s.messages[ids[i]]
      if (m && m.role === 'agent' && !m.parentRunId) return m.id
    }
    return null
  })

/** 该会话当前打开的文件 tab 列表。 */
export const useOpenFiles = (conversationId: string): string[] =>
  useAppStore(useShallow((s) => s.openFilesByConv[conversationId] ?? []))

/** 该会话当前激活的 tab id（'chat' 或文件路径）。 */
export const useActiveTab = (conversationId: string): string =>
  useAppStore((s) => s.activeTabByConv[conversationId] ?? 'chat')

/** 该会话当前所有待审批的 fs_write（review 模式下 agent 想改文件，等用户决定）。 */
export const usePendingWrites = (conversationId: string | null): PendingWrite[] =>
  useAppStore(useShallow((s) => (conversationId ? s.pendingWritesByConv[conversationId] ?? [] : [])))

/** 该会话当前所有待审批的关键 bash 命令。 */
export const usePendingBashCommands = (conversationId: string | null): PendingBashCommand[] =>
  useAppStore(
    useShallow((s) =>
      conversationId ? s.pendingBashCommandsByConv[conversationId] ?? [] : [],
    ),
  )

/** 该会话当前所有待回答的 ask_user（agent 通过结构化问答让用户选）。 */
export const usePendingQuestions = (conversationId: string | null): PendingQuestion[] =>
  useAppStore(
    useShallow((s) =>
      conversationId ? s.pendingQuestionsByConv[conversationId] ?? [] : [],
    ),
  )

/** 该会话的未读消息数。0 = 无未读。 */
export const useUnreadCount = (conversationId: string): number =>
  useAppStore((s) => s.unreadByConv[conversationId] ?? 0)

/** 累计该会话所有 run 的 token 用量 + 上次 run 的 input prompt 长度（用于 ctx 仪表）+ per-agent 拆分。 */
export interface ConversationUsageTotal {
  inputTokens: number
  outputTokens: number
  cacheCreationTokens: number
  cacheReadTokens: number
  totalTokens: number
  /** 最近一次有 usage 的 run 的 input prompt token 数（context window 仪表用） */
  lastInputTokens: number
  /** key = agentId，value = 该 agent 的累计 input+output tokens */
  byAgent: Record<string, number>
  /** key = modelId，value = 累计 input+output tokens */
  byModel: Record<string, number>
  /** 累计了多少个有 usage 的 run（用于显示 "N 次响应"） */
  runCount: number
}

export const useConversationUsageTotal = (conversationId: string | null): ConversationUsageTotal => {
  // 三个数据源：
  //   runs map —— streaming 时实时填，含 lastInputTokens / model / agentId（最准）
  //   messages map —— 从 DB 加载（刷新页面后唯一可用），通过 usageVersionByConv 触发重算避免每个 part.delta 重渲染
  //   agents map —— 取 model 兜底（messages 不存 model）
  const runs = useAppStore((s) => (conversationId ? s.runsByConv[conversationId] : undefined))
  const usageVersion = useAppStore((s) =>
    conversationId ? s.usageVersionByConv?.[conversationId] ?? 0 : 0,
  )
  const agents = useAppStore((s) => s.agents)
  return useMemo(() => {
    void usageVersion
    const result: ConversationUsageTotal = {
      inputTokens: 0,
      outputTokens: 0,
      cacheCreationTokens: 0,
      cacheReadTokens: 0,
      totalTokens: 0,
      lastInputTokens: 0,
      byAgent: {},
      byModel: {},
      runCount: 0,
    }
    // 优先用 runs（实时性 + model 字段最准）；空则从 messages 兜底（刷新页面后唯一可用的源）
    let hasRunUsage = false
    if (runs) {
      let latestRunWithUsage = -1
      for (const run of Object.values(runs)) {
        const u = run.usage
        if (!u) continue
        hasRunUsage = true
        result.inputTokens += u.inputTokens
        result.outputTokens += u.outputTokens
        result.cacheCreationTokens += u.cacheCreationTokens
        result.cacheReadTokens += u.cacheReadTokens
        result.runCount++
        const sub = u.inputTokens + u.outputTokens
        result.byAgent[run.agentId] = (result.byAgent[run.agentId] ?? 0) + sub
        if (u.model) result.byModel[u.model] = (result.byModel[u.model] ?? 0) + sub
        if (run.startedAt > latestRunWithUsage) {
          latestRunWithUsage = run.startedAt
          result.lastInputTokens = u.lastInputTokens ?? u.inputTokens
        }
      }
    }

    if (!hasRunUsage && conversationId) {
      const state = useAppStore.getState()
      const messageIds = state.messageIdsByConv[conversationId]
      const messages = state.messages
      if (messageIds) {
        // 走 messages 兜底：按 run_id 去重统计 runCount；按 message 累加 token；
        // model 通过 agent.modelId 推断（messages 不存 model，跑过的模型若已切换无法准确还原）
        const seenRuns = new Set<string>()
        let latestMsgCreatedAt = -1
        for (const mid of messageIds) {
          const m = messages[mid]
          if (!m || !m.usage || m.role !== 'agent') continue
          const u = m.usage
          result.inputTokens += u.inputTokens
          result.outputTokens += u.outputTokens
          result.cacheReadTokens += u.cacheReadTokens
          if (m.runId && !seenRuns.has(m.runId)) {
            seenRuns.add(m.runId)
            result.runCount++
          }
          const sub = u.inputTokens + u.outputTokens
          if (m.agentId) {
            result.byAgent[m.agentId] = (result.byAgent[m.agentId] ?? 0) + sub
            const modelId = agents[m.agentId]?.modelId
            if (modelId) result.byModel[modelId] = (result.byModel[modelId] ?? 0) + sub
          }
          if (m.createdAt > latestMsgCreatedAt) {
            latestMsgCreatedAt = m.createdAt
            result.lastInputTokens = u.inputTokens
          }
        }
      }
    }

    result.totalTokens =
      result.inputTokens + result.outputTokens + result.cacheCreationTokens + result.cacheReadTokens
    return result
  }, [conversationId, runs, usageVersion, agents])
}

export const useBotList = (): BotRecord[] => {
  const map = useAppStore((s) => s.bots)
  return useMemo(
    () =>
      Object.values(map).sort((a, b) => {
        const aArch = a.state === 'archived' ? 1 : 0
        const bArch = b.state === 'archived' ? 1 : 0
        if (aArch !== bArch) return aArch - bArch
        return b.updatedAt - a.updatedAt
      }),
    [map],
  )
}
