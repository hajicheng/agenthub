'use client'

import {
  AlertTriangle,
  Archive,
  Bot,
  CircleHelp,
  Download,
  Rocket,
  Settings,
  Sparkles,
  Trash2,
  Workflow,
  X,
} from 'lucide-react'
import { nanoid } from 'nanoid'
import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useShallow } from 'zustand/react/shallow'

import { ComposerAttachmentStrip } from '@/components/chat/composer/ComposerAttachmentStrip'
import { ComposerBannerStack } from '@/components/chat/composer/ComposerBannerStack'
import { ComposerFooterBar, PROTECTED_SEND_MODES } from '@/components/chat/composer/ComposerFooterBar'
import { ComposerSurface } from '@/components/chat/composer/ComposerSurface'
import { useComposerAttachmentIntake } from '@/components/chat/composer/use-composer-attachment-intake'
import { useComposerResize } from '@/components/chat/composer/use-composer-resize'
import { MentionMenu } from '@/components/mention-menu'
import { QuotedMessage } from '@/components/quoted-message'
import { SlashCommandHelpDialog } from '@/components/slash-command-help-dialog'
import { SlashCommandMenu, type SlashCommandItem } from '@/components/slash-command-menu'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Textarea } from '@/components/ui/textarea'
import type { AgentRow, MessageRow } from '@/db/schema'
import { detectMentionTrigger, findMentions, mentionOptions, type Mention } from '@/lib/agent-mentions'
import {
  MessageConflictError,
  type MessageDispatchMode,
  abortRun,
  clearConversationHistory as clearConversationHistoryAPI,
  compactConversation as compactConversationAPI,
  fetchAttachments,
  fetchMessages,
  fetchRuntimeSnapshot,
  queueRunInput,
  reviseDispatchPlan,
  sendMessage as sendMessageAPI,
  updateQueueItem,
} from '@/lib/api'
import { buildConversationExportMarkdown, downloadMarkdownFile } from '@/lib/conversation-export'
import { emitUiCommand } from '@/lib/ui-command-events'
import { cn } from '@/lib/utils'
import { controlWorkflowRun, fetchActiveWorkflowRuns } from '@/lib/ws/workflow-ws-service'
import { getModelLimits } from '@/shared/model-registry'
import type { QueuedRunInput, QueueMode, RunInputMode } from '@/shared/types'
import {
  useAppStore,
  useConversationUsageTotal,
  usePendingAttachments,
  usePendingPlanReviewForConversation,
  useTopLevelRunningRuns,
} from '@/stores/app-store'
import { useWorkflowStore } from '@/stores/workflow-store'

interface SlashTrigger {
  start: number
  query: string
}

const SLASH_COMMANDS: SlashCommandItem[] = [
  {
    id: 'workflow',
    command: '/workflow',
    label: '触发工作流',
    description: '临时指定其他工作流运行：/workflow <名称或 ID> -- <任务>（已绑定会话直接发送即可执行）',
    icon: Workflow,
  },
  {
    id: 'deploy',
    command: '/deploy',
    label: '部署产物',
    description: '部署当前会话的网页产物',
    icon: Rocket,
  },
  {
    id: 'compact',
    command: '/compact',
    label: '压缩上下文',
    description: '将早期对话压缩成后续模型读取的摘要',
    icon: Archive,
  },
  {
    id: 'help',
    command: '/help',
    label: '命令帮助',
    description: '查看可用命令',
    icon: CircleHelp,
  },
  {
    id: 'export',
    command: '/export',
    label: '导出会话',
    description: '下载当前会话的 Markdown 记录',
    icon: Download,
  },
  {
    id: 'clear',
    command: '/clear',
    label: '清空历史',
    description: '删除当前会话历史消息',
    icon: Trash2,
  },
  {
    id: 'settings',
    command: '/settings',
    label: '设置',
    description: '打开设置',
    icon: Settings,
  },
  {
    id: 'agents',
    command: '/agents',
    label: 'Agents',
    description: '打开 Agent 管理',
    icon: Bot,
  },
]

type ComposerProps = { conversationId: string; workflowName?: string }

function MessageInputImpl({ conversationId, workflowName }: ComposerProps) {
  const [content, setContent] = useState('')
  const [slashTrigger, setSlashTrigger] = useState<SlashTrigger | null>(null)
  const [mentionTrigger, setMentionTrigger] = useState<ReturnType<typeof detectMentionTrigger>>(null)
  const [mentionIndex, setMentionIndex] = useState(0)
  const [selectedMentions, setSelectedMentions] = useState<Mention[]>([])
  const [slashHighlight, setSlashHighlight] = useState(0)
  const [slashHelpOpen, setSlashHelpOpen] = useState(false)
  const [clearHistoryOpen, setClearHistoryOpen] = useState(false)
  const [clearingHistory, setClearingHistory] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [switchingWorkspace, setSwitchingWorkspace] = useState(false)
  const [sending, setSending] = useState(false)
  const [sendError, setSendError] = useState<string | null>(null)
  const [aborting, setAborting] = useState(false)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const { uploading, intake: handleFileSelect, dragging, remove } =
    useComposerAttachmentIntake(conversationId, textareaRef, setSendError)
  const { height: customHeight, resizing, startResize, resetHeight } = useComposerResize()
  const fileInputRef = useRef<HTMLInputElement>(null)

  const addLocalUserMessage = useAppStore((s) => s.addLocalUserMessage)
  const upsertMessage = useAppStore((s) => s.upsertMessage)
  const replaceLocalMessageId = useAppStore((s) => s.replaceLocalMessageId)
  const removeMessages = useAppStore((s) => s.removeMessages)
  const clearConversationHistory = useAppStore((s) => s.clearConversationHistory)
  const conversation = useAppStore((s) => s.conversations[conversationId])
  const botRecord = useAppStore((s) => (conversation?.botId ? s.bots[conversation.botId] : null))
  const agents = useAppStore((s) => s.agents)
  const usageTotal = useConversationUsageTotal(conversationId)

  const boundId = conversation?.workflowId ?? null
  const [binding, setBinding] = useState(boundId)
  const [dispatchMode, setDispatchMode] = useState<MessageDispatchMode>(boundId ? 'workflow' : 'chat')
  if (binding !== boundId) {
    setBinding(boundId)
    setDispatchMode(boundId ? 'workflow' : 'chat')
  }
  const workflowMode = dispatchMode === 'workflow'
  const activeWorkflow = useAppStore((s) => Object.values(s.workflowRuns).find((run) =>
    run.conversationId === conversationId && ['queued', 'running', 'waiting_approval'].includes(run.status)))
  const [cancelling, setCancelling] = useState(false)
  const openCanvas = useWorkflowStore((s) => s.openConversationWorkflow)
  const workflowLabel = workflowName ?? '关联编排'

  const runningRuns = useTopLevelRunningRuns(conversationId)
  const pendingPlan = usePendingPlanReviewForConversation(conversationId)
  const [revisionPlanId, setRevisionPlanId] = useState<string | null>(null)
  const planReview = !workflowMode && pendingPlan?.planId === revisionPlanId ? pendingPlan : null
  const isRunning = runningRuns.length > 0 || pendingPlan !== null
  const activeRun = runningRuns.at(-1)
  const stopping = aborting || runningRuns.some((run) => run.state === 'stopping')
  const protectedRun = activeRun?.phase === 'tool' || activeRun?.state === 'waiting_signal'
    || activeRun?.state === 'sleeping' || pendingPlan !== null

  const pending = usePendingAttachments(conversationId)
  const addPendingAttachment = useAppStore((s) => s.addPendingAttachment)
  const removePendingAttachment = useAppStore((s) => s.removePendingAttachment)
  const clearPendingAttachments = useAppStore((s) => s.clearPendingAttachments)
  const [queueMode, setQueueMode] = useState<QueueMode>('follow_up')
  const queueRequest = useRef<{ fingerprint: string; id: string } | null>(null)
  const returning = useRef(new Set<string>())
  const [restored, setRestored] = useState<QueuedRunInput[]>([])
  const restoredIds = useRef(new Set<string>())
  const returned = useAppStore(useShallow((s) => (s.runtimeQueueByConv[conversationId] ?? []).filter((item) => item.status === 'returned')))

  const replyTargetId = useAppStore((s) => s.replyTargetByConv[conversationId])
  const replyMessage = useAppStore((s) => (replyTargetId ? s.messages[replyTargetId] : null))
  const setReplyTarget = useAppStore((s) => s.setReplyTarget)
  const pendingQuote = useAppStore((s) => s.pendingQuoteForInput)
  const setPendingQuote = useAppStore((s) => s.setPendingQuote)

  const contextPercent = useMemo(() => {
    if (!conversation || usageTotal.lastInputTokens <= 0) return 0
    let maxCtx = 0
    for (const aid of conversation.agentIds) {
      const agent = agents[aid]
      if (!agent) continue
      const effectiveModelId = conversation.runtimeOverrides?.agents?.[aid]?.modelId ?? botRecord?.modelId ?? agent.modelId
      const limits = getModelLimits(agent.modelProvider, effectiveModelId)
      if (limits.contextWindow > maxCtx) maxCtx = limits.contextWindow
    }
    if (maxCtx <= 0) return 0
    return (usageTotal.lastInputTokens / maxCtx) * 100
  }, [agents, botRecord?.modelId, conversation, usageTotal.lastInputTokens])

  const botGroup = conversation?.botGroup
  const mentionCandidates = useMemo(() => {
    if (!botGroup) return Object.values(agents)
    const members = botGroup.members.map(m => ({
      ...agents[m.agentId], id: m.id, name: m.name, description: m.purpose || '群成员',
    }))
    return [{ ...members[0], id: 'everyone', name: 'everyone', description: '所有成员' }, ...members]
  }, [agents, botGroup])
  const memberIds = useMemo(() => botGroup ? mentionCandidates.map(a => a.id) : conversation?.agentIds,
    [botGroup, mentionCandidates, conversation?.agentIds])
  const options = useMemo(() => mentionTrigger && !planReview
    ? mentionOptions(mentionCandidates, memberIds ?? [], mentionTrigger.query)
    : [], [mentionCandidates, memberIds, mentionTrigger, planReview])

  const explicitCommand = !pending.length && !replyTargetId && !pendingQuote
    && /^\/(?:workflow(?:\s|$)|deploy(?:\s+art_[0-9a-z]+)?$)/i.test(content.trim())

  const mentionedAgentIds = useMemo(() => {
    if (botGroup || explicitCommand || planReview || !content.includes('@')) return []
    const matches = findMentions(content, Object.values(agents), conversation?.agentIds, selectedMentions)
    return [...new Set(matches.map(({ agent }) => agent.id))]
  }, [agents, botGroup, content, conversation?.agentIds, explicitCommand, planReview, selectedMentions])

  const target = agents[mentionedAgentIds[0]]
  const wrongAgent = !!target && isRunning && activeRun?.agentId !== target.id
  const blocked = botGroup ? isRunning || !!activeWorkflow : target ? wrongAgent : workflowMode && (!!activeWorkflow || isRunning)

  const restore = useCallback(async (items: QueuedRunInput[]) => {
    items = items.filter((item) => !restoredIds.current.has(item.id))
    if (!items.length) return
    const ids = new Set(items.flatMap((item) => item.attachmentIds))
    const attachments = ids.size ? await fetchAttachments(conversationId) : []
    const draft = items.map((item) => item.content).filter(Boolean).join('\n\n')
    if (draft) setContent((current) => [current, draft].filter(Boolean).join('\n\n'))
    for (const attachment of attachments) {
      if (ids.has(attachment.id)) addPendingAttachment(conversationId, attachment)
    }
    for (const item of items) restoredIds.current.add(item.id)
    setRestored((current) => [...current, ...items])
    textareaRef.current?.focus()
  }, [addPendingAttachment, conversationId])

  useEffect(() => {
    const drafts = returned.filter((item) => returning.current.has(item.runId))
    if (!drafts.length) return
    drafts.forEach((item) => returning.current.delete(item.runId))
    void restore(drafts).catch((err: Error) => setSendError(err.message))
  }, [restore, returned])

  useEffect(() => {
    if (pendingQuote) textareaRef.current?.focus()
  }, [pendingQuote])

  const isGroup = conversation?.mode === 'group'

  const slashCommands = useMemo<SlashCommandItem[]>(
    () =>
      SLASH_COMMANDS.map((command) => {
        if (command.id === 'deploy') {
          return {
            ...command,
            description:
              pending.length > 0 || uploading.length > 0
                ? '请先移除附件'
                : isRunning
                  ? '请先中止正在运行的 Agent'
                  : command.description,
            disabled: sending || isRunning || pending.length > 0 || uploading.length > 0,
          }
        }
        if (command.id === 'compact') {
          return {
            ...command,
            description:
              pending.length > 0 || uploading.length > 0
                ? '请先移除附件'
                : command.description,
            disabled: sending || isRunning || pending.length > 0 || uploading.length > 0,
          }
        }
        if (command.id === 'export') {
          return {
            ...command,
            description: exporting ? '正在导出当前会话' : command.description,
            disabled: exporting,
          }
        }
        if (command.id === 'clear') {
          return {
            ...command,
            description: isRunning
              ? '请先中止正在运行的 Agent'
              : clearingHistory
                ? '正在清空会话历史'
                : command.description,
            disabled: isRunning || clearingHistory,
          }
        }
        return command
      }),
    [clearingHistory, exporting, isRunning, pending.length, sending, uploading.length],
  )

  const filteredSlashCommands = useMemo(() => {
    if (!slashTrigger) return []
    const q = slashTrigger.query.toLowerCase()
    if (!q) return slashCommands
    return slashCommands.filter((command) =>
      [command.id, command.command, command.command.slice(1), command.label, command.description]
        .some((value) => value.toLowerCase().includes(q)),
    )
  }, [slashTrigger, slashCommands])

  useEffect(() => {
    setSlashHighlight(0)
  }, [slashTrigger?.query, filteredSlashCommands.length])

  useEffect(() => {
    setContent('')
    setSendError(null)
    setSlashTrigger(null)
  }, [conversationId])

  const detectSlashTrigger = (text: string, cursor: number): SlashTrigger | null => {
    const beforeCursor = text.slice(0, cursor)
    const slashIndex = beforeCursor.lastIndexOf('/')
    if (slashIndex < 0) return null
    if (beforeCursor.slice(0, slashIndex).trim().length > 0) return null
    const query = beforeCursor.slice(slashIndex + 1)
    if (/\s/.test(query)) return null
    return { start: slashIndex, query }
  }

  const updateInputTriggers = (text: string, cursor: number) => {
    const slash = detectSlashTrigger(text, cursor)
    const mention = detectMentionTrigger(text, cursor)
    const next = slash && (!mention || slash.start > mention.start) ? slash : null
    const complete = mention && selectedMentions.some(({ name }) => mention.query.startsWith(name + ' '))
    const nextMention = next || complete ? null : mention
    if (nextMention?.start !== mentionTrigger?.start || nextMention?.query !== mentionTrigger?.query) {
      setMentionTrigger(nextMention)
      setMentionIndex(0)
    }
    setSlashTrigger((prev) => {
      if (prev === null && next === null) return prev
      if (prev && next && prev.start === next.start && prev.query === next.query) return prev
      return next
    })
  }

  const selectMention = (agent: AgentRow) => {
    if (!mentionTrigger) return
    const { start, query } = mentionTrigger
    const prefix = content.slice(0, start) + '@' + agent.name + ' '
    setContent(prefix + content.slice(start + query.length + 1))
    setSelectedMentions((prev) => [...prev.filter((item) => item.name !== agent.name), { id: agent.id, name: agent.name }])
    setMentionTrigger(null)
    requestAnimationFrame(() => {
      textareaRef.current?.focus()
      textareaRef.current?.setSelectionRange(prefix.length, prefix.length)
    })
  }

  const handleChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const value = e.target.value
    setContent(value)
    if (selectedMentions.length) setSelectedMentions(selectedMentions.filter(({ name }) => value.includes('@' + name)))
    updateInputTriggers(value, e.target.selectionStart)
  }

  const handleSelect = () => {
    const cursor = textareaRef.current?.selectionStart ?? 0
    updateInputTriggers(content, cursor)
  }

  useEffect(() => {
    const field = textareaRef.current
    function mention(event: Event) {
      const agent = (event as CustomEvent<Mention>).detail
      const start = field?.selectionStart ?? 0
      const prefix = '@' + agent.name + ' '
      setContent((value) => value.slice(0, start) + prefix + value.slice(start))
      setSelectedMentions((list) => [...list.filter((a) => a.name !== agent.name), agent])
      requestAnimationFrame(() => {
        field?.focus()
        field?.setSelectionRange(start + prefix.length, start + prefix.length)
      })
    }
    function fillDraft(event: Event) {
      const text = (event as CustomEvent<{ text?: string }>).detail?.text
      if (!text) return
      setSlashTrigger(null)
      setMentionTrigger(null)
      setSelectedMentions([])
      setContent(text)
      requestAnimationFrame(() => {
        field?.focus()
        field?.setSelectionRange(text.length, text.length)
      })
    }
    field?.addEventListener('chat-mention', mention)
    field?.addEventListener('chat-fill-draft', fillDraft)
    return () => {
      field?.removeEventListener('chat-mention', mention)
      field?.removeEventListener('chat-fill-draft', fillDraft)
    }
  }, [])

  const clearSlashCommandInput = () => {
    setSelectedMentions([])
    setMentionTrigger(null)
    setContent('')
    setSlashTrigger(null)
  }

  const clearComposerDraft = () => {
    clearSlashCommandInput()
    clearPendingAttachments(conversationId)
    if (pendingQuote) setPendingQuote(null)
    if (replyTargetId) setReplyTarget(conversationId, null)
  }

  const executeExportCommand = async () => {
    if (exporting) return
    clearSlashCommandInput()
    setExporting(true)
    try {
      const messages = await fetchMessages(conversationId)
      const markdown = buildConversationExportMarkdown({ agents, conversation, conversationId, messages })
      downloadMarkdownFile(conversation?.title ?? conversationId, markdown)
    } catch (err) {
      setSendError(err instanceof Error ? err.message : String(err))
    } finally {
      setExporting(false)
    }
  }

  const confirmClearHistory = async () => {
    if (clearingHistory || isRunning) return
    setClearingHistory(true)
    try {
      const result = await clearConversationHistoryAPI(conversationId)
      clearConversationHistory(conversationId, result.conversation)
      clearComposerDraft()
      setClearHistoryOpen(false)
    } catch (err) {
      setSendError(err instanceof Error ? err.message : String(err))
    } finally {
      setClearingHistory(false)
    }
  }

  const executeCompactCommand = async () => {
    if (sending || isRunning || pending.length > 0 || uploading.length > 0) return
    clearSlashCommandInput()
    if (pendingQuote) setPendingQuote(null)
    if (replyTargetId) setReplyTarget(conversationId, null)
    setSending(true)
    try {
      const result = await compactConversationAPI(conversationId)
      upsertMessage(result.message)
    } catch (err) {
      setSendError(err instanceof Error ? err.message : String(err))
    } finally {
      setSending(false)
    }
  }

  const upsertReturnedMessages = (messages: MessageRow[] | undefined) => {
    for (const message of messages ?? []) upsertMessage(message)
  }

  const executeDeployCommand = async () => {
    if (sending || isRunning || pending.length > 0 || uploading.length > 0) return
    clearSlashCommandInput()
    if (pendingQuote) setPendingQuote(null)
    if (replyTargetId) setReplyTarget(conversationId, null)

    const tempId = `temp_${nanoid()}`
    addLocalUserMessage({ tempId, conversationId, content: '/deploy', attachments: [] })
    setSending(true)
    try {
      const result = await sendMessageAPI(conversationId, { content: '/deploy' })
      replaceLocalMessageId(tempId, result.messageId)
      upsertReturnedMessages(result.messages)
    } catch (err) {
      setSendError(err instanceof Error ? err.message : String(err))
    } finally {
      setSending(false)
    }
  }

  const executeSlashCommand = async (command: SlashCommandItem) => {
    if (command.disabled) return
    switch (command.id) {
      case 'workflow':
        setContent('/workflow ')
        setSlashTrigger(null)
        textareaRef.current?.focus()
        break
      case 'deploy':
        await executeDeployCommand()
        break
      case 'compact':
        await executeCompactCommand()
        break
      case 'help':
        clearSlashCommandInput()
        setSlashHelpOpen(true)
        break
      case 'export':
        await executeExportCommand()
        break
      case 'clear':
        clearSlashCommandInput()
        setClearHistoryOpen(true)
        break
      case 'settings':
        clearSlashCommandInput()
        emitUiCommand('open-settings')
        break
      case 'agents':
        clearSlashCommandInput()
        emitUiCommand('open-agents')
        break
      default:
        break
    }
  }

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) return
    if (options.length) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault()
        const step = e.key === 'ArrowDown' ? 1 : -1
        setMentionIndex((i) => (i + step + options.length) % options.length)
        return
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault()
        selectMention((options[mentionIndex] ?? options[0]).agent)
        return
      }
      if (e.key === 'Escape') {
        e.preventDefault()
        setMentionTrigger(null)
        return
      }
    }
    const deployWithContext = boundId && content.trim() === '/deploy' && (pending.length > 0 || replyTargetId || pendingQuote)
    if (!isRunning && !deployWithContext && slashTrigger && filteredSlashCommands.length > 0) {
      if (e.key === 'ArrowDown') {
        e.preventDefault()
        setSlashHighlight((i) => (i + 1) % filteredSlashCommands.length)
        return
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault()
        setSlashHighlight((i) => (i - 1 + filteredSlashCommands.length) % filteredSlashCommands.length)
        return
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault()
        const command = filteredSlashCommands[slashHighlight]
        if (command) void executeSlashCommand(command)
        return
      }
      if (e.key === 'Escape') {
        e.preventDefault()
        setSlashTrigger(null)
        return
      }
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      void submit()
    }
  }

  const submit = async () => {
    if (stopping || blocked || switchingWorkspace) return
    const text = content.trim()
    const hasAttachments = pending.length > 0

    const restoreText = () => setContent((current) => [content, current].filter(Boolean).join('\n\n'))
    if (planReview) {
      if (!text || sending) return
      setSendError(null)
      setContent('')
      setSending(true)
      try {
        await reviseDispatchPlan(conversationId, planReview.planId, text)
        setRevisionPlanId(null)
      } catch (err) {
        restoreText()
        setSendError(err instanceof Error ? err.message : String(err))
      } finally {
        setSending(false)
      }
      return
    }

    if ((!text && !hasAttachments) || sending || uploading.length > 0) return
    setSendError(null)

    const exactSlashCommand = slashCommands.find((command) => command.id !== 'workflow' && command.command === text)
    if (exactSlashCommand && !activeRun && (!boundId || exactSlashCommand.id !== 'deploy')) {
      await executeSlashCommand(exactSlashCommand)
      return
    }

    const finalContent = pendingQuote
      ? `<quoted_selection source="${pendingQuote.sourceLabel}"${pendingQuote.artifactId ? ` artifactId="${pendingQuote.artifactId}"` : ''}${pendingQuote.filePath ? ` filePath="${pendingQuote.filePath}"` : ''}>\n${pendingQuote.text}\n</quoted_selection>\n\n${text}`
      : text

    const acknowledgeRestored = async () => {
      await Promise.allSettled(restored.map((item) => updateQueueItem(item, { action: 'cancel' })))
      for (const item of restored) restoredIds.current.delete(item.id)
      setRestored((current) => current.filter((item) => !restored.some((sent) => sent.id === item.id)))
    }
    const attachmentIds = pending.map((attachment) => attachment.id)
    const clearSubmittedDraft = () => {
      clearSlashCommandInput()
      clearPendingAttachments(conversationId)
      if (pendingQuote) setPendingQuote(null)
      if (replyTargetId) setReplyTarget(conversationId, null)
    }
    const restoreSubmittedDraft = () => {
      restoreText()
      setSelectedMentions((prev) => [...selectedMentions, ...prev])
      for (const attachment of pending) addPendingAttachment(conversationId, attachment)
      const current = useAppStore.getState()
      if (current.activeConversationId === conversationId && pendingQuote && !current.pendingQuoteForInput) setPendingQuote(pendingQuote)
      if (replyTargetId && !current.replyTargetByConv[conversationId]) setReplyTarget(conversationId, replyTargetId)
    }

    if ((!workflowMode || target) && activeRun && !explicitCommand) {
      const mode: RunInputMode = protectedRun ? queueMode : 'interrupt'
      const fingerprint = JSON.stringify([activeRun.id, mode, finalContent, attachmentIds])
      if (queueRequest.current?.fingerprint !== fingerprint) {
        queueRequest.current = { fingerprint, id: nanoid() }
      }
      const requestId = queueRequest.current.id
      clearSubmittedDraft()
      setSending(true)
      try {
        const result = await queueRunInput(conversationId, activeRun.id, {
          mode, content: finalContent, attachmentIds, requestId,
        })
        queueRequest.current = null
        if (result.action === 'interrupted') upsertMessage(result.message)
        await acknowledgeRestored()
      } catch (err) {
        restoreSubmittedDraft()
        setSendError(err instanceof Error ? err.message : String(err))
      } finally {
        setSending(false)
      }
      return
    }

    const tempId = `temp_${nanoid()}`
    const parentId = replyTargetId ?? undefined
    addLocalUserMessage({
      tempId,
      conversationId,
      content: finalContent,
      mentionedAgentIds,
      parentMessageId: parentId,
      attachments: pending,
    })
    clearSubmittedDraft()
    setSending(true)

    try {
      const result = await sendMessageAPI(conversationId, {
        content: finalContent,
        parentMessageId: parentId,
        attachmentIds,
        dispatchMode: boundId ? dispatchMode : undefined,
        mentionedAgentIds: mentionedAgentIds.length ? mentionedAgentIds : undefined,
      })
      replaceLocalMessageId(tempId, result.messageId)
      upsertReturnedMessages(result.messages)
      await acknowledgeRestored()
    } catch (err) {
      removeMessages(conversationId, [tempId])
      restoreSubmittedDraft()
      setSendError(err instanceof Error ? err.message : String(err))
      if (workflowMode && err instanceof MessageConflictError) {
        void fetchActiveWorkflowRuns().then((events) => useAppStore.getState().applyEvents(events)).catch(() => {})
      }
    } finally {
      setSending(false)
    }
  }

  const abortAll = async (action: 'abort' | 'pause' | 'rollback' = 'abort') => {
    if (stopping) return
    setAborting(true)
    try {
      const runIds = new Set(runningRuns.map((run) => run.id))
      if (pendingPlan) runIds.add(pendingPlan.runId)
      if (action === 'abort') for (const runId of runIds) returning.current.add(runId)
      await Promise.all(Array.from(runIds, (runId) => abortRun(runId, action)))
      useAppStore.getState().setRuntimeSnapshot(conversationId, await fetchRuntimeSnapshot(conversationId))
    } catch (err) {
      setSendError(err instanceof Error ? err.message : String(err))
    } finally {
      setAborting(false)
    }
  }

  const handleCancelWorkflow = async () => {
    if (!activeWorkflow) return
    setCancelling(true)
    setSendError(null)
    try {
      await controlWorkflowRun(activeWorkflow.runId, 'cancel')
    } catch (err) {
      setSendError(err instanceof Error ? err.message : String(err))
    } finally {
      setCancelling(false)
    }
  }

  const canSubmit = !switchingWorkspace && !blocked && (Boolean(content.trim()) || pending.length > 0) && !sending && uploading.length === 0

  return (
    <div className="relative shrink-0">
      <ComposerBannerStack
        conversationId={conversationId}
        sendError={sendError}
        wrongAgent={wrongAgent}
        mentionTarget={target}
        workflowMode={workflowMode}
        activeWorkflowRunId={activeWorkflow?.runId ?? null}
        cancellingWorkflow={cancelling}
        onCancelWorkflow={() => void handleCancelWorkflow()}
        restoreQueueItems={restore}
        restoredQueueIds={restored.map((item) => item.id)}
      />

      <ComposerSurface
        contextPercent={contextPercent}
        draggingContainer={dragging}
        resizing={resizing}
        onStartResize={(event) => startResize(event, textareaRef.current?.offsetHeight ?? 44)}
        onResetResize={resetHeight}
      >
        <MentionMenu botGroup={botGroup} options={options} highlightedIndex={mentionIndex} onHighlight={setMentionIndex} onSelect={selectMention} />
        <SlashCommandMenu
          commands={slashTrigger ? filteredSlashCommands : []}
          highlightedIndex={slashHighlight}
          onHighlight={setSlashHighlight}
          onSelect={(command) => void executeSlashCommand(command)}
        />

        {replyMessage && (
          <div className="px-3 pt-2.5">
            <QuotedMessage
              message={replyMessage}
              variant="compose"
              onDismiss={() => setReplyTarget(conversationId, null)}
            />
          </div>
        )}

        {pendingQuote && (
          <div className="mx-3 mt-2.5 flex items-start gap-2 rounded-xl border border-primary/25 bg-primary/5 px-2.5 py-2 text-xs">
            <Sparkles className="mt-0.5 size-3 shrink-0 text-primary" />
            <div className="min-w-0 flex-1">
              <div className="font-medium text-primary">
                {pendingQuote.kind === 'ask' ? '提问' : '改写'} · {pendingQuote.sourceLabel}
              </div>
              <pre className="mt-0.5 line-clamp-3 whitespace-pre-wrap break-words font-mono text-[10px] text-muted-foreground">
                {pendingQuote.text}
              </pre>
            </div>
            <button
              type="button"
              onClick={() => setPendingQuote(null)}
              className="shrink-0 rounded p-0.5 text-muted-foreground hover:bg-accent hover:text-foreground"
              title="取消引用"
            >
              <X className="size-3" />
            </button>
          </div>
        )}

        <ComposerAttachmentStrip
          pending={pending}
          uploading={uploading}
          onRemovePending={(id) => removePendingAttachment(conversationId, id)}
          onCancelUploading={(job) => remove(job)}
          onRetryUploading={(job) => {
            remove(job)
            handleFileSelect([job.file])
          }}
        />

        <Textarea
          ref={textareaRef}
          data-testid="composer-input"
          value={content}
          onChange={handleChange}
          onSelect={handleSelect}
          onKeyDown={handleKeyDown}
          placeholder={
            botGroup ? blocked ? '成员正在回复，请等待完成或先停止…' : '发送到群聊，输入 @ 指定回复成员…'
              : workflowMode
              ? activeWorkflow
                ? `编排「${workflowLabel}」正在运行中，可停止后重试或切回普通对话`
                : isRunning
                  ? '普通对话正在运行，请等待完成或先停止后再执行编排'
                  : `按「${workflowLabel}」编排执行，Enter 发送，Shift+Enter 换行`
              : planReview
                ? '对委派任务提修改意见，或在上方批准或拒绝…'
                : isRunning
                  ? (protectedRun ? PROTECTED_SEND_MODES[queueMode].detail : '输入可直接打断当前回复')
                  : isGroup
                    ? '向主 Agent 发送消息，Enter 发送，Shift+Enter 换行，支持粘贴或拖入图片…'
                    : '输入消息，Enter 发送，Shift+Enter 换行，支持粘贴或拖入图片…'
          }
          style={customHeight ? { height: `${customHeight}px`, maxHeight: `${customHeight}px` } : undefined}
          className={cn(
            'min-h-[44px] max-h-[220px] resize-none rounded-none border-0 bg-transparent px-3.5 pb-1.5 pt-3 text-sm shadow-none focus-visible:border-transparent focus-visible:ring-0 dark:bg-transparent',
            customHeight !== null && '[field-sizing:fixed]',
          )}
        />

        <input
          ref={fileInputRef}
          type="file"
          multiple
          className="hidden"
          onChange={(e) => {
            void handleFileSelect(e.target.files)
            e.target.value = ''
          }}
        />

        <ComposerFooterBar
          workspaceBusy={switchingWorkspace || Boolean(activeWorkflow) || uploading.length > 0}
          onSwitchingWorkspace={setSwitchingWorkspace}
          conversation={conversation}
          sending={sending}
          planReviewActive={Boolean(planReview)}
          hasPendingPlan={Boolean(pendingPlan)}
          onTogglePlanReview={() => {
            if (!pendingPlan) return
            setRevisionPlanId(planReview ? null : pendingPlan.planId)
            textareaRef.current?.focus()
          }}
          onPickFiles={() => fileInputRef.current?.click()}
          boundWorkflowId={boundId}
          workflowLabel={workflowLabel}
          dispatchMode={dispatchMode}
          onDispatchModeChange={(mode) => {
            setDispatchMode(mode)
            setRevisionPlanId(null)
            setSendError(null)
          }}
          onOpenWorkflowCanvas={async () => {
            if (!boundId) return
            try {
              await openCanvas(boundId, conversationId)
              useAppStore.getState().setSidebarMode('orchestration')
            } catch (err) {
              setSendError(err instanceof Error ? err.message : String(err))
            }
          }}
          mentionedAgent={target}
          showQueueModeControl={Boolean(!botGroup && !workflowMode && activeRun && protectedRun && !planReview)}
          queueMode={queueMode}
          onQueueModeChange={setQueueMode}
          onPolicyError={setSendError}
          primaryActions={{
            isRunning,
            stopping,
            canRollback: Boolean(activeRun?.canRollback),
            planReviewActive: Boolean(planReview),
            canSubmit,
            sending,
            onAbort: (action) => void abortAll(action),
            onSubmit: () => void submit(),
          }}
        />
      </ComposerSurface>

      {clearHistoryOpen && (
        <Dialog
          open={clearHistoryOpen}
          onOpenChange={(open) => {
            if (!clearingHistory) setClearHistoryOpen(open)
          }}
        >
          <DialogContent>
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <AlertTriangle className="size-4 text-destructive" />
                清空会话历史？
              </DialogTitle>
              <DialogDescription>
                将删除当前会话的所有历史消息、运行记录和上下文压缩摘要，无法撤销。产物、附件和
                workspace 文件不会被删除。
              </DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                disabled={clearingHistory}
                onClick={() => setClearHistoryOpen(false)}
              >
                取消
              </Button>
              <Button
                type="button"
                variant="destructive"
                disabled={clearingHistory || isRunning}
                onClick={() => void confirmClearHistory()}
              >
                {clearingHistory ? '清空中...' : '清空历史'}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}

      {slashHelpOpen && (
        <SlashCommandHelpDialog
          open={slashHelpOpen}
          commands={SLASH_COMMANDS}
          onOpenChange={setSlashHelpOpen}
        />
      )}
    </div>
  )
}

const ConversationComposer = memo(MessageInputImpl)

export function MessageInput(props: ComposerProps) {
  return <ConversationComposer key={props.conversationId} {...props} />
}
