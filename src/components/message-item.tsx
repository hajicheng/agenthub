'use client'

import { BookmarkPlus, Copy, Check, CornerUpLeft, Loader2, Pencil, Pin, RotateCcw, Star, Trash2 } from 'lucide-react'
import dynamic from 'next/dynamic'
import { memo, useEffect, useMemo, useState } from 'react'

import { AgentInfoPopover } from '@/components/agent-info-popover'
import { SaveToMemoryDialog, type MemoryTargetOption } from '@/components/bots/save-to-memory-dialog'
import { EditMessageInput } from '@/components/edit-message-input'
import { MessageMentions } from '@/components/markdown'
import { PartList } from '@/components/message-parts'
import { QuotedMessage } from '@/components/quoted-message'
import { AgentAvatar } from '@/components/agent-avatar'
import { BotAvatar } from '@/components/bots/bot-avatar'
import { ImageGallery } from '@/components/chat/image-lightbox'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { editAndResendMessage, regenerateLastResponse, toggleMessagePin, withdrawMessage } from '@/lib/api'
import { cn } from '@/lib/utils'
import type { MessageRow } from '@/db/schema'
import { PIN_LIMIT_PER_CONVERSATION } from '@/shared/constants'
import type { MessagePart } from '@/shared/types'
import { selectDispatchForMessage, useAppStore } from '@/stores/app-store'

const DispatchPlanCard = dynamic(
  () => import('@/components/dispatch-plan-card').then((m) => m.DispatchPlanCard),
  { ssr: false },
)

const TIME_FORMATTER = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit' })

function findDelegationCallIds(parts: MessagePart[]) {
  const ids = new Set<string>()
  for (const part of parts) {
    if (part.type !== 'tool_use' || part.toolName !== 'delegate_task') continue
    const args = part.args
    if (
      args !== null &&
      typeof args === 'object' &&
      typeof (args as Record<string, unknown>).agentId === 'string' &&
      ((args as Record<string, unknown>).agentId as string).length > 0 &&
      typeof (args as Record<string, unknown>).task === 'string' &&
      ((args as Record<string, unknown>).task as string).length > 0
    ) {
      ids.add(part.callId)
    }
  }
  return ids
}

function MessageItemImpl({
  message,
  groupedWithPrev, groupedWithNext,
  isLatestUser = false,
  isLatestAgent = false,
}: {
  message: MessageRow
  groupedWithPrev?: boolean
  groupedWithNext?: boolean
  isLatestUser?: boolean
  isLatestAgent?: boolean
}) {
  const agent = useAppStore((s) => (message.agentId ? s.agents[message.agentId] : null))
  const dispatch = useAppStore((s) =>
    message.role === 'agent' ? selectDispatchForMessage(s, message.id) : null,
  )
  const delegationCallIds = useMemo(() => findDelegationCallIds(message.parts), [message.parts])
  const visibleParts = useMemo(
    () =>
      delegationCallIds.size
        ? message.parts.filter(
            (part) =>
              (part.type !== 'tool_use' && part.type !== 'tool_result') ||
              !delegationCallIds.has(part.callId),
          )
        : message.parts,
    [delegationCallIds, message.parts],
  )
  const setReplyTarget = useAppStore((s) => s.setReplyTarget)
  const highlightMessage = useAppStore((s) => s.highlightMessage)
  const isHighlighted = useAppStore((s) => s.highlightedMessageId === message.id)
  const isBookmarked = useAppStore((s) =>
    s.conversations[message.conversationId]?.bookmarkedMessageIds?.includes(message.id) ?? false,
  )
  const isPinned = useAppStore((s) =>
    s.conversations[message.conversationId]?.pinnedMessageIds?.includes(message.id) ?? false,
  )
  const pinnedCount = useAppStore(
    (s) => s.conversations[message.conversationId]?.pinnedMessageIds?.length ?? 0,
  )
  const setPinnedMessageIds = useAppStore((s) => s.setPinnedMessageIds)
  const parentMessage = useAppStore((s) =>
    message.parentMessageId ? s.messages[message.parentMessageId] : null,
  )
  const removeMessages = useAppStore((s) => s.removeMessages)
  const removeArtifacts = useAppStore((s) => s.removeArtifacts)
  const upsertMessage = useAppStore((s) => s.upsertMessage)

  const isUser = message.role === 'user'
  const mentionAgents = useAppStore((s) => isUser && message.mentionedAgentIds.length ? s.agents : null)
  const botGroup = useAppStore(s => s.conversations[message.conversationId]?.botGroup)
  const mentions = useMemo(() => {
    if (!mentionAgents) return []
    if (botGroup) return [...botGroup.members.filter(m => message.mentionedAgentIds.includes(m.id)),
      { id: 'everyone', name: 'everyone' }, { id: 'everyone', name: '所有人' }]
    return message.mentionedAgentIds.map(id => mentionAgents[id]).filter(Boolean)
  }, [mentionAgents, botGroup, message.mentionedAgentIds])
  const bot = useAppStore((s) => {
    const conversation = s.conversations[message.conversationId]
    return conversation?.isBot && !conversation.botGroup ? conversation : null
  })
  const botRecord = useAppStore((s) => {
    const conversation = s.conversations[message.conversationId]
    return conversation?.botId ? s.bots[conversation.botId] : null
  })
  const member = botGroup?.members.find(m => m.id === message.botId)
  const name = isUser ? '我' : message.role === 'system' ? '系统' : message.botName ?? botRecord?.name ?? bot?.title ?? agent?.name ?? 'Unknown'
  const showWithdrawAndEdit = isUser && isLatestUser
  const showRegenerate = !isUser && isLatestAgent && message.status !== 'streaming'

  const [editing, setEditing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [confirmWithdraw, setConfirmWithdraw] = useState(false)
  const [memoryDialogOpen, setMemoryDialogOpen] = useState(false)

  const visibleMemoryText = useMemo(
    () => message.parts.filter((p) => p.type === 'text').map((p) => p.content).join('\n').trim(),
    [message.parts],
  )
  const memoryTargets: MemoryTargetOption[] = useMemo(() => {
    if (botGroup) {
      return botGroup.members
        .filter((m) => !m.missing && m.state !== 'archived')
        .map((m) => ({ id: m.id, name: m.name, avatar: m.avatar }))
    }
    if (botRecord && botRecord.state === 'active') {
      return [{ id: botRecord.id, name: botRecord.name, avatar: botRecord.avatar }]
    }
    return []
  }, [botGroup, botRecord])
  const canSaveToMemory = Boolean(visibleMemoryText && memoryTargets.length > 0 && message.status !== 'streaming')

  const group = useAppStore(s => s.conversations[message.conversationId]?.mode === 'group')
  const [copyStatus, setCopyStatus] = useState<'已复制' | '复制失败' | null>(null)
  useEffect(() => {
    if (!copyStatus) return
    const timer = setTimeout(() => setCopyStatus(null), 1800)
    return () => clearTimeout(timer)
  }, [copyStatus])
  const initialText = message.parts.filter(p => p.type === 'text').map(p => p.content).join('\n')
  const copyText = message.parts.flatMap(p => p.type === 'text' ? [p.content] :
    p.type === 'code' ? ['```' + p.language + '\n' + p.content + '\n```'] : []).join('\n')
  const images = isUser ? message.parts.flatMap(p => p.type === 'image_attachment'
    ? [{ id: p.attachmentId, fileName: p.fileName }] : []) : []
  const mediaOnly = images.length > 0 && !parentMessage &&
    message.parts.every(p => p.type === 'image_attachment' || (p.type === 'text' && !p.content.trim()))

  const jumpToParent = () => {
    if (!parentMessage) return
    const el = document.getElementById(`message-${parentMessage.id}`)
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }
    highlightMessage(parentMessage.id)
  }

  const handleWithdraw = async () => {
    if (busy) return
    setBusy(true)
    try {
      const { deletedMessageIds, deletedArtifactIds } = await withdrawMessage(
        message.id,
        message.conversationId,
      )
      removeMessages(message.conversationId, deletedMessageIds)
      if (deletedArtifactIds.length > 0) removeArtifacts(deletedArtifactIds)
      setConfirmWithdraw(false)
    } catch (err) {
      console.error('[MessageItem] withdraw failed', err)
    } finally {
      setBusy(false)
    }
  }

  const handleEditCommit = async (next: string) => {
    if (busy) return
    setBusy(true)
    try {
      const result = await editAndResendMessage(
        message.id,
        message.conversationId,
        next,
      )
      // 先删旧的，再 upsert 新的：避免「最后一条 user」selector 在中间态找不到目标
      removeMessages(message.conversationId, result.deletedMessageIds)
      if (result.deletedArtifactIds.length > 0) removeArtifacts(result.deletedArtifactIds)
      upsertMessage(result.newMessage)
      result.messages?.forEach(upsertMessage)
      setEditing(false)
    } catch (err) {
      console.error('[MessageItem] edit failed', err)
    } finally {
      setBusy(false)
    }
  }

  const handleRegenerate = async () => {
    if (busy) return
    setBusy(true)
    try {
      const result = await regenerateLastResponse(message.conversationId)
      removeMessages(message.conversationId, result.deletedMessageIds)
      if (result.deletedArtifactIds.length > 0) removeArtifacts(result.deletedArtifactIds)
      // 新 run 的事件会通过 SSE 流回来，store reducer 会插入新 message
    } catch (err) {
      console.error('[MessageItem] regenerate failed', err)
    } finally {
      setBusy(false)
    }
  }

  const handleTogglePin = async () => {
    // 未 pin 且已达上限 → 按钮 disabled 拦截，这里不会触发；服务端兜底
    if (busy) return
    setBusy(true)
    try {
      const result = await toggleMessagePin(message.id, message.conversationId)
      setPinnedMessageIds(message.conversationId, result.pinnedMessageIds)
    } catch (err) {
      console.error('[MessageItem] toggle pin failed', err)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div
      id={`message-${message.id}`}
      data-role={message.role}
      data-status={message.status}
      className={cn(
        'relative min-w-0 first:mt-0', groupedWithPrev ? 'mt-1' : 'mt-5',
      )}
    >
      <div className={cn('flex min-w-0 flex-col gap-1', isUser && 'items-end')}>
        {isUser || groupedWithPrev ? <span className="sr-only">{name}</span> : (
          <div className="mb-1 flex items-center gap-1.5 text-xs text-muted-foreground">
            {agent && group && (!message.botId || member) ? <>
              <button type="button" title={'提及 ' + name} className="flex items-center gap-1.5 font-medium text-foreground"
                onClick={e => e.currentTarget.closest('main')?.querySelector('[data-testid="composer-input"]')
                  ?.dispatchEvent(new CustomEvent('chat-mention', { detail: { id: member?.id ?? agent.id, name } }))}>
                {member ? <BotAvatar avatar={member.avatar} className="size-[22px] rounded-md" />
                  : <AgentAvatar agent={agent} size="xs" className="size-[22px]" />}{name}
              </button>
              {!member && agent.isOrchestrator && <span className="rounded bg-primary/10 px-1 text-primary">主控</span>}
              <AgentInfoPopover agent={agent} infoOnly />
              <span className="min-w-0 truncate">{member?.purpose || agent.description}</span>
            </> : <>
              {bot ? <BotAvatar avatar={bot.botProfile?.avatar} className="size-5 rounded-md" />
                : agent && <AgentInfoPopover agent={agent} size="xs" avatarClassName="size-5" />}
              <span className="font-medium text-foreground/85">{name}</span>
              {bot && agent && <AgentInfoPopover agent={agent} infoOnly />}
              <span className="truncate">{(agent && bot?.runtimeOverrides?.agents?.[agent.id]?.modelId) ?? botRecord?.modelId ?? agent?.modelId}</span>
            </>}
          </div>
        )}

        <div
          data-selection-target="message"
          data-selection-label={isUser ? '我的消息' : `${name} 的消息`}
          className={cn(
            'min-w-0 [overflow-wrap:anywhere]',
            isUser ? 'max-w-[82%] overflow-hidden rounded-2xl' : 'w-full',
            isUser && !mediaOnly && 'bg-message px-3.5 py-2.5 text-message-foreground',
            isUser && images.length > 1 && 'w-96',
            isUser && groupedWithPrev && 'rounded-tr-md',
            isUser && groupedWithNext && 'rounded-br-md',
            message.status === 'error' && 'rounded-xl border border-destructive/25 bg-destructive/5 px-3.5 py-2.5',
            editing && 'w-full max-w-xl',
            isHighlighted && 'message-glow',
          )}
        >
          {/* 编辑模式：textarea 取代 parts */}
          {editing ? (
            <EditMessageInput
              key={message.id}
              initial={initialText}
              submitting={busy}
              onCommit={(next) => void handleEditCommit(next)}
              onCancel={() => setEditing(false)}
            />
          ) : (
            <>
              {/* 被引用消息预览，点击跳转到原消息 */}
              {parentMessage && (
                <div className="mb-2">
                  <QuotedMessage
                    message={parentMessage}
                    variant="preview"
                    onClick={jumpToParent}
                  />
                </div>
              )}

              {!!images.length && <ImageGallery images={images} />}
              <MessageMentions value={mentions}>
                <PartList
                  parts={images.length ? visibleParts.filter(p => p.type !== 'image_attachment') : visibleParts}
                  conversationId={message.conversationId}
                  isStreaming={message.status === 'streaming'}
                />
              </MessageMentions>
              {Array.from(delegationCallIds, (callId) => (
                <DispatchPlanCard key={callId} message={message} dispatch={dispatch} callId={callId} />
              ))}
              {!delegationCallIds.size && dispatch?.plan.map((task) => (
                <DispatchPlanCard key={task.id} message={message} dispatch={dispatch} taskId={task.id} />
              ))}
            </>
          )}
        </div>

        {!editing && (
          <div className={cn('flex h-6 items-center gap-2 text-[11px] text-muted-foreground/70 tabular-nums',
            isUser && 'flex-row-reverse', groupedWithNext && 'h-5')}>
            <span>{formatTime(message.createdAt)}</span>
            {message.status === 'aborted' && <span className="rounded-full bg-muted px-2">已中止</span>}
            {isBookmarked && (
              <span className="text-amber-500" title="已收藏（导航书签）">
                <Star className="size-3 fill-amber-400" />
              </span>
            )}
            {isPinned && (
              <span className="text-primary" title="已 pin（注入 LLM 长期上下文）">
                <Pin className="size-3 fill-primary" />
              </span>
            )}
            {message.status === 'streaming' && (
              <Loader2 className="size-3 animate-spin text-muted-foreground/70" />
            )}
            {/* Agent 消息的 token 用量小标，hover 看拆分 */}
            {!isUser && message.usage && (
              <span
                className="cursor-help font-mono text-[10px] text-muted-foreground/60"
                title={`新 Input: ${message.usage.inputTokens.toLocaleString()}\nOutput: ${message.usage.outputTokens.toLocaleString()}${message.usage.cacheReadTokens > 0 ? `\nCache 命中: ${message.usage.cacheReadTokens.toLocaleString()}` : ''}`}
              >
                {formatTokenShort(
                  message.usage.inputTokens +
                    message.usage.outputTokens +
                    message.usage.cacheReadTokens,
                )}{' '}
                tok
              </span>
            )}
            <div className="message-actions flex items-center gap-2 text-muted-foreground">
              {copyText && <button type="button" title="复制正文" onClick={async () => {
                try {
                  await navigator.clipboard.writeText(copyText)
                  setCopyStatus('已复制')
                } catch {
                  setCopyStatus('复制失败')
                }
              }}>
                {copyStatus === '已复制' ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
              </button>}
              {copyStatus && <span role="status" className={copyStatus === '已复制' ? 'sr-only' : 'text-destructive'}>
                {copyStatus}
              </span>}
              <button
                type="button"
                onClick={() => setReplyTarget(message.conversationId, message.id)}
                className="transition hover:text-foreground"
                title="引用回复"
              >
                <CornerUpLeft className="size-3.5" />
              </button>
              {canSaveToMemory && (
                <button
                  type="button"
                  onClick={() => setMemoryDialogOpen(true)}
                  className="transition hover:text-foreground"
                  title="记到 Bot"
                  aria-label="记到 Bot"
                >
                  <BookmarkPlus className="size-3.5" />
                </button>
              )}
              <button
                type="button"
                onClick={() => void handleTogglePin()}
                disabled={busy || (!isPinned && pinnedCount >= PIN_LIMIT_PER_CONVERSATION)}
                className={cn(
                  'transition disabled:opacity-30',
                  isPinned ? 'text-primary hover:text-primary/80' : 'hover:text-foreground',
                )}
                title={
                  isPinned
                    ? '取消 pin（不再注入 LLM 上下文）'
                    : pinnedCount >= PIN_LIMIT_PER_CONVERSATION
                      ? `已达 ${PIN_LIMIT_PER_CONVERSATION} 条上限，请先取消其它 pin`
                      : 'Pin 此消息（注入 LLM 长期上下文）'
                }
              >
                <Pin className={cn('size-3.5', isPinned && 'fill-primary')} />
              </button>
              {showWithdrawAndEdit && (
                <>
                  <button
                    type="button"
                    onClick={() => setEditing(true)}
                    disabled={busy}
                    className="transition hover:text-foreground disabled:opacity-30"
                    title="编辑文字并重发（保留附件）"
                  >
                    <Pencil className="size-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirmWithdraw(true)}
                    disabled={busy}
                    className="transition hover:text-red-600 disabled:opacity-30"
                    title="撤回此消息及之后的回复"
                  >
                    <Trash2 className="size-3.5" />
                  </button>
                </>
              )}
              {showRegenerate && (
                <button
                  type="button"
                  onClick={() => void handleRegenerate()}
                  disabled={busy}
                  className="transition hover:text-foreground disabled:opacity-30"
                  title="重新生成（删除当前回答，重新让 agent 回答最后一条提问）"
                >
                  <RotateCcw className={cn('size-3.5', busy && 'animate-spin')} />
                </button>
              )}
            </div>
          </div>
        )}
      </div>

      {memoryDialogOpen && (
        <SaveToMemoryDialog
          initialText={visibleMemoryText}
          targets={memoryTargets}
          defaultBotId={botGroup ? undefined : botRecord?.id}
          requireExplicitChoice={Boolean(botGroup)}
          onOpenChange={setMemoryDialogOpen}
        />
      )}
      {confirmWithdraw && (
        <Dialog
          open={confirmWithdraw}
          onOpenChange={(open) => !busy && setConfirmWithdraw(open)}
        >
          <DialogContent>
            <DialogHeader>
              <DialogTitle>撤回这条消息？</DialogTitle>
              <DialogDescription>
                你发送的这条消息以及其后所有 Agent 的回复和产物会被一并删除，无法恢复。
              </DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button variant="outline" onClick={() => setConfirmWithdraw(false)} disabled={busy}>
                取消
              </Button>
              <Button
                variant="default"
                className="bg-red-600 hover:bg-red-700"
                onClick={() => void handleWithdraw()}
                disabled={busy}
              >
                {busy ? '撤回中…' : '撤回'}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </div>
  )
}

export const MessageItem = memo(MessageItemImpl)
MessageItem.displayName = 'MessageItem'

function formatTime(ts: number): string {
  return TIME_FORMATTER.format(ts)
}

function formatTokenShort(n: number): string {
  if (n < 1000) return `${n}`
  if (n < 1_000_000) return `${(n / 1000).toFixed(n < 10_000 ? 1 : 1)}k`
  return `${(n / 1_000_000).toFixed(2)}M`
}
