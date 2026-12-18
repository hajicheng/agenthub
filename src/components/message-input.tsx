'use client'

import {
  Archive,
  AlertTriangle,
  Bot,
  ChevronDown,
  CircleHelp,
  Download,
  Paperclip,
  Pause,
  Rocket,
  Send,
  Settings,
  Sparkles,
  Square,
  Trash2,
  Workflow,
  X,
} from 'lucide-react'
import { nanoid } from 'nanoid'
import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useShallow } from 'zustand/react/shallow'

import { AttachmentChip, PendingAttachmentChip } from '@/components/attachment-chip'
import { MentionMenu } from '@/components/mention-menu'
import { detectMentionTrigger, findMentions, mentionOptions, type Mention } from '@/lib/agent-mentions'
import { QuotedMessage } from '@/components/quoted-message'
import { RuntimeQueue } from '@/components/RuntimeControls'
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
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Textarea } from '@/components/ui/textarea'
import type { AgentRow, ConversationWithMeta, MessageRow } from '@/db/schema'
import {
  MessageConflictError,
  type MessageDispatchMode,
  abortRun,
  fetchRuntimeSnapshot,
  clearConversationHistory as clearConversationHistoryAPI,
  compactConversation as compactConversationAPI,
  fetchMessages,
  fetchAttachments,
  queueRunInput,
  reviseDispatchPlan,
  sendMessage as sendMessageAPI,
  updateQueueItem,
  uploadAttachment as uploadAttachmentAPI,
} from '@/lib/api'
import { controlWorkflowRun, fetchActiveWorkflowRuns } from '@/lib/ws/workflow-ws-service'
import { useWorkflowStore } from '@/stores/workflow-store'
import { getToolDisplayName } from '@/lib/tool-display'
import { emitUiCommand } from '@/lib/ui-command-events'
import type { QueuedRunInput, QueueMode, RunInputMode } from '@/shared/types'
import { useAppStore, usePendingAttachments, usePendingPlanReviewForConversation, useTopLevelRunningRuns } from '@/stores/app-store'

interface SlashTrigger {
  start: number
  query: string
}

const protectedSendModes: Record<QueueMode, { label: string; detail: string }> = {
  follow_up: { label: '排队执行', detail: '当前任务结束后再执行' },
  steer: { label: '调整当前任务', detail: '在当前工具批次结束后插话纠偏' },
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

function buildConversationExportMarkdown({
  agents,
  conversation,
  conversationId,
  messages,
}: {
  agents: Record<string, AgentRow>
  conversation: ConversationWithMeta | undefined
  conversationId: string
  messages: MessageRow[]
}): string {
  const title = conversation?.title ?? conversationId
  const lines = [
    `# ${title}`,
    '',
    `- Conversation ID: ${conversationId}`,
    `- Exported At: ${new Date().toISOString()}`,
    `- Messages: ${messages.length}`,
    '',
  ]

  messages.forEach((message, index) => {
    lines.push(`## ${index + 1}. ${messageAuthor(message, agents)}`)
    lines.push('')
    lines.push(`_Status: ${message.status} | Created: ${new Date(message.createdAt).toISOString()}_`)
    lines.push('')
    for (const part of message.parts) {
      lines.push(renderMessagePartForExport(part))
      lines.push('')
    }
  })

  return lines.join('\n').trimEnd() + '\n'
}

function messageAuthor(message: MessageRow, agents: Record<string, AgentRow>): string {
  if (message.role === 'user') return 'User'
  if (message.role === 'system') return 'System'
  return message.agentId ? (agents[message.agentId]?.name ?? `Agent ${message.agentId}`) : 'Agent'
}

function renderMessagePartForExport(part: MessageRow['parts'][number]): string {
  switch (part.type) {
    case 'text':
      return part.content
    case 'thinking':
      return `> Thinking\n>\n${blockquote(part.content)}`
    case 'code':
      return ['```' + (part.language ?? ''), part.content, '```'].join('\n')
    case 'tool_use':
      return [
        `Tool Use: ${getToolDisplayName(part.toolName)} (${part.toolName})`,
        '```json',
        stringifyForExport(part.args),
        '```',
      ].join('\n')
    case 'tool_result':
      return [
        `Tool Result${part.isError ? ' (error)' : ''}: ${part.callId}`,
        '```json',
        stringifyForExport(part.result),
        '```',
      ].join('\n')
    case 'artifact_ref':
      return `[Artifact: ${part.artifactId}]`
    case 'deploy_status':
      return part.deployment.status === 'ready'
        ? `[Deployment: ${part.deployment.title} ${formatDeploymentSourceLabel(part.deployment)} (${part.deployment.previewPath})]`
        : `[Deployment failed: ${part.deployment.title} (${part.deployment.error ?? 'unknown error'})]`
    case 'deploy_candidates':
      return `[Deployment candidates: ${part.candidates
        .map((candidate) => `${candidate.title} v${candidate.version} (${candidate.artifactId})`)
        .join(', ')}]`
    case 'image_attachment':
    case 'file_attachment':
      return `[Attachment: ${part.fileName} (${part.attachmentId}, ${part.mimeType}, ${part.size} bytes)]`
  }
}

function formatDeploymentSourceLabel(
  deployment: Extract<MessageRow['parts'][number], { type: 'deploy_status' }>['deployment'],
): string {
  if (deployment.sourceType === 'workspace') {
    return `workspace=${deployment.workspacePath ?? 'unknown'}`
  }
  return `v${deployment.version}`
}

function blockquote(text: string): string {
  return text
    .split('\n')
    .map((line) => `> ${line}`)
    .join('\n')
}

function stringifyForExport(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

function downloadMarkdownFile(title: string, content: string): void {
  const timestamp = new Date().toISOString().replace(/[:.]/g, '-')
  const fileName = `${safeFileName(title)}-${timestamp}.md`
  const blob = new Blob([content], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = fileName
  document.body.append(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 0)
}

function safeFileName(value: string): string {
  const cleaned = value.replace(/[\\/:*?"<>|]+/g, '-').replace(/\s+/g, ' ').trim()
  return (cleaned || 'conversation').slice(0, 80)
}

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
  const [sending, setSending] = useState(false)
  const [sendError, setSendError] = useState<string | null>(null)
  const [aborting, setAborting] = useState(false)
  const [uploading, setUploading] = useState<Array<{ tempId: string; name: string }>>([])

  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)

  const addLocalUserMessage = useAppStore((s) => s.addLocalUserMessage)
  const upsertMessage = useAppStore((s) => s.upsertMessage)
  const replaceLocalMessageId = useAppStore((s) => s.replaceLocalMessageId)
  const removeMessages = useAppStore((s) => s.removeMessages)
  const clearConversationHistory = useAppStore((s) => s.clearConversationHistory)
  const conversation = useAppStore((s) => s.conversations[conversationId])
  const agents = useAppStore((s) => s.agents)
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
  // 委派待审批时，输入框接收用户的修改意见。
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

  // 引用回复目标
  const replyTargetId = useAppStore((s) => s.replyTargetByConv[conversationId])
  const replyMessage = useAppStore((s) => (replyTargetId ? s.messages[replyTargetId] : null))
  const setReplyTarget = useAppStore((s) => s.setReplyTarget)
  const pendingQuote = useAppStore((s) => s.pendingQuoteForInput)
  const setPendingQuote = useAppStore((s) => s.setPendingQuote)
  const options = useMemo(() => mentionTrigger && !planReview
    ? mentionOptions(Object.values(agents), conversation?.agentIds ?? [], mentionTrigger.query)
    : [], [agents, conversation?.agentIds, mentionTrigger, planReview])
  const explicitCommand = !pending.length && !replyTargetId && !pendingQuote
    && /^\/(?:workflow(?:\s|$)|deploy(?:\s+art_[0-9a-z]+)?$)/i.test(content.trim())
  const mentionedAgentIds = useMemo(() => {
    if (explicitCommand || planReview || !content.includes('@')) return []
    const matches = findMentions(content, Object.values(agents), conversation?.agentIds, selectedMentions)
    return [...new Set(matches.map(({ agent }) => agent.id))]
  }, [agents, content, conversation?.agentIds, explicitCommand, planReview, selectedMentions])
  const target = agents[mentionedAgentIds[0]]
  const wrongAgent = !!target && isRunning && activeRun?.agentId !== target.id
  const blocked = target ? wrongAgent : workflowMode && (!!activeWorkflow || isRunning)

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

  // 拿到 pendingQuote 后聚焦输入框，方便用户立刻输指令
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
      [
        command.id,
        command.command,
        command.command.slice(1),
        command.label,
        command.description,
      ].some((value) => value.toLowerCase().includes(q)),
    )
  }, [slashTrigger, slashCommands])

  useEffect(() => {
    setSlashHighlight(0)
  }, [slashTrigger?.query, filteredSlashCommands.length])

  // 切换会话清空 state（pending 由 store 自己分桶，不需要在这里清）
  useEffect(() => {
    setContent('')
    setSendError(null)
    setSlashTrigger(null)
    setUploading([])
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

  // 光标移动（鼠标点击 / 方向键）也要重新判断
  const handleSelect = () => {
    const cursor = textareaRef.current?.selectionStart ?? 0
    updateInputTriggers(content, cursor)
  }

  const removePending = (id: string) => {
    removePendingAttachment(conversationId, id)
  }

  const handleFileSelect = async (files: FileList | null) => {
    if (!files || files.length === 0) return
    const list = Array.from(files)
    const placeholders = list.map((f) => ({ tempId: nanoid(), name: f.name }))
    setUploading((prev) => [...prev, ...placeholders])

    await Promise.all(
      list.map(async (file, i) => {
        const tempId = placeholders[i].tempId
        try {
          const att = await uploadAttachmentAPI(conversationId, file)
          addPendingAttachment(conversationId, att)
        } catch (err) {
          console.error('[MessageInput] upload failed', err)
        } finally {
          setUploading((prev) => prev.filter((p) => p.tempId !== tempId))
        }
      }),
    )
  }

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
      const markdown = buildConversationExportMarkdown({
        agents,
        conversation,
        conversationId,
        messages,
      })
      downloadMarkdownFile(conversation?.title ?? conversationId, markdown)
    } catch (err) {
      console.error('[MessageInput] export failed', err)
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
      console.error('[MessageInput] clear history failed', err)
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
      console.error('[MessageInput] compact failed', err)
    } finally {
      setSending(false)
    }
  }

  const executeDeployCommand = async () => {
    if (sending || isRunning || pending.length > 0 || uploading.length > 0) return
    clearSlashCommandInput()
    if (pendingQuote) setPendingQuote(null)
    if (replyTargetId) setReplyTarget(conversationId, null)

    const tempId = `temp_${nanoid()}`
    addLocalUserMessage({
      tempId,
      conversationId,
      content: '/deploy',
      attachments: [],
    })
    setSending(true)
    try {
      const result = await sendMessageAPI(conversationId, { content: '/deploy' })
      replaceLocalMessageId(tempId, result.messageId)
      upsertReturnedMessages(result.messages)
    } catch (err) {
      console.error('[MessageInput] deploy failed', err)
    } finally {
      setSending(false)
    }
  }

  const upsertReturnedMessages = (messages: MessageRow[] | undefined) => {
    for (const message of messages ?? []) upsertMessage(message)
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
        setSlashHighlight(
          (i) => (i - 1 + filteredSlashCommands.length) % filteredSlashCommands.length,
        )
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
    // 默认 Enter 提交
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      void submit()
    }
  }

  const submit = async () => {
    if (stopping || blocked) return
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

    // 选区改写：把 pendingQuote 注入消息开头（XML 块给 LLM 当上下文）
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

  return (
    <div className="relative shrink-0 border-t bg-background p-3">
      <RuntimeQueue conversationId={conversationId} restore={restore} restored={restored.map((item) => item.id)} />
      {/* 引用预览 */}
      {replyMessage && (
        <div className="mb-2">
          <QuotedMessage
            message={replyMessage}
            variant="compose"
            onDismiss={() => setReplyTarget(conversationId, null)}
          />
        </div>
      )}

      {/* 选区改写引用块 */}
      {pendingQuote && (
        <div className="mb-2 flex items-start gap-2 rounded-md border border-[#3370FF]/30 bg-[#3370FF]/5 px-2 py-1.5 text-xs">
          <Sparkles className="mt-0.5 size-3 shrink-0 text-[#3370FF]" />
          <div className="min-w-0 flex-1">
            <div className="font-medium text-[#3370FF]">
              {pendingQuote.kind === 'ask' ? '提问' : '改写'} · {pendingQuote.sourceLabel}
            </div>
            <pre className="mt-0.5 line-clamp-3 whitespace-pre-wrap break-words font-mono text-[10px] text-muted-foreground">
              {pendingQuote.text}
            </pre>
            <div className="mt-0.5 text-[10px] text-muted-foreground/70">
              {pendingQuote.kind === 'ask'
                ? '在下方输入框写你的问题，发送时会带上这段引用一起发给 Agent'
                : '在下方输入框写改写指令，发送时会作为引用一起发给 Agent'}
            </div>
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

      {/* Attachments chips */}
      {(pending.length > 0 || uploading.length > 0) && (
        <div className="mb-2 flex flex-wrap gap-2">
          {pending.map((a) => (
            <AttachmentChip
              key={a.id}
              attachment={{
                id: a.id,
                fileName: a.fileName,
                size: a.size,
                mimeType: a.mimeType,
                kind: a.kind,
              }}
              context="compose"
              onRemove={() => removePending(a.id)}
            />
          ))}
          {uploading.map((u) => (
            <PendingAttachmentChip key={u.tempId} fileName={u.name} />
          ))}
        </div>
      )}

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

      <MentionMenu options={options} highlightedIndex={mentionIndex} onHighlight={setMentionIndex} onSelect={selectMention} />
      <SlashCommandMenu
        commands={slashTrigger ? filteredSlashCommands : []}
        highlightedIndex={slashHighlight}
        onHighlight={setSlashHighlight}
        onSelect={(command) => void executeSlashCommand(command)}
      />

      {wrongAgent ? (
        <p role="alert" className="mb-1 text-xs text-destructive">请先等待或停止当前回复后再 @ 其他 Agent</p>
      ) : target && (
        <p role="status" className="mb-1 text-xs text-primary">
          本次将直连 {target.name} 回复{workflowMode ? '（跳过编排，下条恢复）' : ''}
        </p>
      )}
      {workflowMode && activeWorkflow && <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
        <span role="status">{target ? '编排仍在运行' : '编排正在运行，可 @Agent 直连、停止编排或切回普通对话'}</span>
        <Button size="sm" variant="destructive" disabled={cancelling} onClick={async () => {
          setCancelling(true)
          setSendError(null)
          try {
            await controlWorkflowRun(activeWorkflow.runId, 'cancel')
          } catch (err) {
            setSendError(err instanceof Error ? err.message : String(err))
          } finally {
            setCancelling(false)
          }
        }}><Square className="size-3" />{cancelling ? '正在停止…' : '停止编排'}</Button>
      </div>}
      {sendError && <p role="alert" className="text-xs text-destructive">{sendError}</p>}

      <div className={boundId ? 'flex flex-wrap items-center gap-2 sm:flex-nowrap' : 'flex items-center gap-2'}>
        <Textarea
          ref={textareaRef}
          data-testid="composer-input"
          value={content}
          onChange={handleChange}
          onSelect={handleSelect}
          onKeyDown={handleKeyDown}
          placeholder={
            workflowMode
              ? activeWorkflow
                ? `编排「${workflowLabel}」正在运行中，可停止后重试或切回普通对话`
                : isRunning
                  ? '普通对话正在运行，请等待完成或先停止后再执行编排'
                  : `按「${workflowLabel}」编排执行，Enter 发送，Shift+Enter 换行`
              : planReview
                ? '对委派任务提修改意见，或在上方批准或拒绝…'
                : isRunning
                  ? (protectedRun ? protectedSendModes[queueMode].detail : '输入可直接打断当前回复')
                  : isGroup
                    ? '向主 Agent 发送消息，Enter 发送，Shift+Enter 换行'
                    : '输入消息，Enter 发送，Shift+Enter 换行'
          }
          className="min-h-[44px] min-w-0 max-h-40 resize-none"
        />

        {/* 文件上传 */}
        <input
          ref={fileInputRef}
          type="file"
          multiple
          className="hidden"
          onChange={(e) => {
            void handleFileSelect(e.target.files)
            e.target.value = '' // 允许同名文件再次选择
          }}
        />
        <div className="flex items-center">
          <Button
            type="button"
            size="icon"
            variant="ghost"
            onClick={() => fileInputRef.current?.click()}
            disabled={sending || Boolean(planReview)}
            title="附件 / 图片"
          >
            <Paperclip className="size-4" />
          </Button>
          {boundId && (
            <DropdownMenu modal={false}>
              <DropdownMenuTrigger render={<Button type="button" variant="ghost" size="sm"
                className={workflowMode ? 'rounded-full bg-primary/10 text-primary' : 'rounded-full text-muted-foreground'} />}>
                {workflowMode && <Workflow className="size-4" />}
                <span className="max-w-[22vw] truncate sm:max-w-40">{workflowMode ? `编排: ${workflowLabel}` : '普通对话'}</span>
                <ChevronDown className="size-3" />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" side="top" className="w-72">
                <DropdownMenuRadioGroup value={dispatchMode} onValueChange={(mode) => {
                  setDispatchMode(mode as MessageDispatchMode)
                  setRevisionPlanId(null)
                  setSendError(null)
                }}>
                  <DropdownMenuRadioItem value="workflow" closeOnClick>
                    <span className="grid gap-0.5">按编排执行（默认）
                      <span className="text-xs text-muted-foreground">发送消息后直接按画布编排运行</span>
                    </span>
                  </DropdownMenuRadioItem>
                  <DropdownMenuRadioItem value="chat" closeOnClick>
                    <span className="grid gap-0.5">普通对话
                      <span className="text-xs text-muted-foreground">仅在本会话内按普通聊天发送，不解绑工作流</span>
                    </span>
                  </DropdownMenuRadioItem>
                </DropdownMenuRadioGroup>
                <DropdownMenuSeparator />
                <DropdownMenuItem onClick={async () => {
                  try {
                    await openCanvas(boundId, conversationId)
                    useAppStore.getState().setSidebarMode('orchestration')
                  } catch (err) {
                    setSendError(err instanceof Error ? err.message : String(err))
                  }
                }}>在画布中查看/编辑</DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          )}
          {!workflowMode && pendingPlan && (
            <Button type="button" variant="ghost" size="sm" aria-pressed={Boolean(planReview)}
              onClick={() => {
                setRevisionPlanId(planReview ? null : pendingPlan.planId)
                textareaRef.current?.focus()
              }}>
              {planReview ? '取消修改' : '修改委派计划'}
            </Button>
          )}
          {!workflowMode && activeRun && protectedRun && !planReview && (
            <DropdownMenu modal={false}>
              <DropdownMenuTrigger render={<Button type="button" variant="ghost" size="sm" aria-label="运行中发送方式" />}>
                {protectedSendModes[queueMode].label}
                <ChevronDown className="size-3 text-muted-foreground" />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" side="top" className="w-64">
                <DropdownMenuRadioGroup value={queueMode} onValueChange={(mode) => setQueueMode(mode as QueueMode)}>
                  {(Object.keys(protectedSendModes) as QueueMode[]).map((mode) => (
                    <DropdownMenuRadioItem key={mode} value={mode} closeOnClick className="min-h-11">
                      <span className="grid gap-0.5">
                        <span>{protectedSendModes[mode].label}</span>
                        <span className="text-xs text-muted-foreground">{protectedSendModes[mode].detail}</span>
                      </span>
                    </DropdownMenuRadioItem>
                  ))}
                </DropdownMenuRadioGroup>
              </DropdownMenuContent>
            </DropdownMenu>
          )}
        </div>
        {isRunning && <>
          {stopping && <span role="status" className="text-xs text-muted-foreground">正在停止…</span>}
          <Button size="icon" variant="outline" title="暂停运行" aria-label="暂停运行" disabled={stopping}
            onClick={() => void abortAll('pause')}><Pause className="size-4" /></Button>
          {activeRun?.canRollback && <Button size="sm" variant="outline" disabled={stopping}
            onClick={() => void abortAll('rollback')}>取消并还原</Button>}
          <Button
            onClick={() => void abortAll()}
            disabled={stopping}
            size="icon"
            variant="destructive"
            title="中止全部"
            data-testid="composer-abort"
          >
            <Square className="size-4 fill-current" />
          </Button>
        </>}
        <Button
          onClick={() => void submit()}
          disabled={blocked || stopping || (!content.trim() && pending.length === 0) || sending || uploading.length > 0}
          size="icon"
          title="发送 (Enter)"
          data-testid="composer-send"
        >
          <Send className="size-4" />
        </Button>
      </div>
    </div>
  )
}

const ConversationComposer = memo(MessageInputImpl)

export function MessageInput(props: ComposerProps) {
  return <ConversationComposer key={props.conversationId} {...props} />
}
