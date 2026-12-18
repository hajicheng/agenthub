'use client'

import { ChevronRight } from 'lucide-react'
import { memo, useState } from 'react'
import { z } from 'zod'

import { AgentAvatar } from '@/components/agent-avatar'
import { Accordion } from '@/components/chat/work-log/WorkLogRow'
import { PartList } from '@/components/message-parts'
import { Button } from '@/components/ui/button'
import type { MessageRow } from '@/db/schema'
import { approvePendingDispatchPlan, rejectPendingDispatchPlan } from '@/lib/api'
import { cn } from '@/lib/utils'
import type { MessagePart } from '@/shared/types'
import { useAppStore, useChildMessages, type DispatchState } from '@/stores/app-store'

const assignmentSchema = z.object({ agentId: z.string().min(1), task: z.string().min(1) })
const resultSchema = z.object({
  taskId: z.string().optional(),
  status: z.enum(['running', 'complete', 'failed', 'aborted', 'rejected', 'revision_requested']),
  summary: z.string().optional(),
  error: z.string().nullish(),
  feedback: z.string().optional(),
  childRunId: z.string().optional(),
  artifactIds: z.array(z.string()).optional(),
})
const errorSchema = z.object({ error: z.string() })

const STATUS_LABELS = {
  pending: '待确认',
  running: '处理中',
  complete: '已完成',
  failed: '失败',
  aborted: '已中止',
  skipped: '已跳过',
  rejected: '已拒绝',
  revision_requested: '已退回修改',
}

export function getDelegationCall(parts: MessagePart[], callId?: string) {
  const call = parts.find((part) => part.type === 'tool_use' && part.toolName === 'delegate_task' && (!callId || part.callId === callId))
  if (call?.type !== 'tool_use') return null
  const assignment = assignmentSchema.safeParse(call.args)
  return assignment.success ? { ...assignment.data, callId: call.callId } : null
}

function DispatchPlanCardImpl({ message, dispatch, callId, taskId }: {
  message: MessageRow
  dispatch: DispatchState | null
  callId?: string
  taskId?: string
}) {
  const assignment = getDelegationCall(message.parts, callId)
  const toolResult = message.parts.find(
    (part) => part.type === 'tool_result' && part.callId === assignment?.callId,
  )
  const parsed = resultSchema.safeParse(toolResult?.type === 'tool_result' ? toolResult.result : undefined)
  const result = parsed.data
  const parsedError = errorSchema.safeParse(toolResult?.type === 'tool_result' ? toolResult.result : undefined)
  const id = result?.taskId ?? taskId ?? (dispatch?.taskStatus[message.id + '.' + callId] ? message.id + '.' + callId : message.id)
  const task = dispatch?.plan.find((item) => item.id === id) ?? (assignment ? { ...assignment, id } : undefined)
  const child = dispatch?.children?.[id]
  const error = result?.error ?? parsedError.data?.error ?? child?.error ?? (!dispatch?.children ? dispatch?.error : undefined)
  const agent = useAppStore((store) => task ? store.agents[task.agentId] : undefined)
  const childId = result?.childRunId ?? child?.runId ?? (!dispatch?.children ? dispatch?.childRunId : undefined)
  const childMessages = useChildMessages(message.conversationId, childId)
  const childRun = useAppStore((store) => childId ? store.runsByConv[message.conversationId]?.[childId] : undefined)
  const [busy, setBusy] = useState(false)
  const [reviewError, setReviewError] = useState<string | null>(null)
  const [userOpen, setUserOpen] = useState<boolean | null>(null)
  if (!task) return null

  const pendingId = dispatch?.reviewStatus === 'pending' ? dispatch.pendingPlanId : undefined
  const latest = childMessages.at(-1)?.status
  const savedStatus = latest === 'error' ? 'failed' : latest === 'aborted' ? 'aborted' : latest === 'complete' ? 'complete' : 'running'
  const status = (result?.status === 'running'
    ? dispatch?.taskStatus[id] ?? (childRun?.status === 'running' ? 'running' : savedStatus)
    : result?.status) ??
    (error ? 'failed' : undefined) ??
    (dispatch?.reviewStatus === 'rejected' || dispatch?.reviewStatus === 'revision_requested'
      ? dispatch.reviewStatus
      : undefined) ??
    dispatch?.taskStatus[task.id] ??
    (message.status === 'streaming' ? 'running' : message.status === 'error' ? 'failed' : 'aborted')

  async function review(action: 'approve' | 'reject') {
    if (busy || !pendingId) return
    setBusy(true)
    setReviewError(null)
    try {
      const submit = action === 'approve' ? approvePendingDispatchPlan : rejectPendingDispatchPlan
      await submit(message.conversationId, pendingId)
    } catch (err) {
      setReviewError(err instanceof Error ? err.message : String(err))
      setBusy(false)
    }
  }

  const running = status === 'running'
  const open = userOpen ?? Boolean(pendingId)
  const hasDetails = Boolean(result?.summary) || !!result?.artifactIds?.length || childMessages.length > 0

  return (
    <div data-testid="delegation-card" className="mt-3 overflow-hidden rounded-xl border border-border/70 bg-card/50 text-sm">
      <button
        type="button"
        aria-expanded={open}
        title={open ? '收起委派详情' : '展开委派详情'}
        onClick={() => setUserOpen(!open)}
        className="flex w-full min-w-0 items-center gap-2 px-3 py-2 text-left transition-colors hover:bg-accent/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
      >
        {agent && <AgentAvatar agent={agent} size="xs" />}
        <span className="shrink-0 text-xs font-medium">{agent?.name ?? task.agentId}</span>
        <span className={cn('min-w-0 flex-1 truncate text-xs', running ? 'live-tool-shine text-secondary-label' : 'text-muted-foreground')}>
          {task.task}
        </span>
        <span className={cn('shrink-0 text-[11px]', status === 'failed' ? 'text-destructive' : 'text-muted-foreground')}>
          {STATUS_LABELS[status]}
        </span>
        <ChevronRight className={cn('size-3 shrink-0 text-muted-foreground/60 transition-transform', open && 'rotate-90')} />
      </button>
      {pendingId && (
        <div className="flex gap-2 px-3 pb-2">
          <Button size="sm" variant="outline" disabled={busy} onClick={() => void review('reject')}>拒绝</Button>
          <Button size="sm" disabled={busy} onClick={() => void review('approve')}>批准任务</Button>
        </div>
      )}
      {(reviewError || error) && <p role="alert" className="px-3 pb-2 text-xs text-destructive">{reviewError ?? error}</p>}
      <Accordion open={open} className="space-y-2 border-t border-border/60 px-3 py-2">
        <p className="max-h-40 overflow-auto whitespace-pre-wrap break-words text-xs text-muted-foreground">{task.task}</p>
        {result?.feedback && <p className="whitespace-pre-wrap text-xs text-muted-foreground">{result.feedback}</p>}
        {hasDetails && (
          <div className="space-y-2">
            <div className="text-[11px] font-medium text-secondary-label">执行详情</div>
            {childMessages.length > 0
              ? childMessages.map((child) => (
                  <PartList
                    key={child.id}
                    parts={child.parts}
                    conversationId={message.conversationId}
                    isStreaming={child.status === 'streaming'}
                  />
                ))
              : result?.summary && <PartList parts={[{ type: 'text', content: result.summary }]} conversationId={message.conversationId} />}
            {!!result?.artifactIds?.length && (
              <PartList
                parts={result.artifactIds.map((artifactId) => ({ type: 'artifact_ref', artifactId }))}
                conversationId={message.conversationId}
              />
            )}
          </div>
        )}
      </Accordion>
    </div>
  )
}

export const DispatchPlanCard = memo(DispatchPlanCardImpl)
DispatchPlanCard.displayName = 'DispatchPlanCard'
