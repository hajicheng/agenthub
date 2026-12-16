'use client'

import { Loader2 } from 'lucide-react'
import { memo, useState } from 'react'
import { z } from 'zod'

import { AgentAvatar } from '@/components/agent-avatar'
import { PartList } from '@/components/message-parts'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import type { MessageRow } from '@/db/schema'
import { approvePendingDispatchPlan, rejectPendingDispatchPlan } from '@/lib/api'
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

  return (
    <Card className="mt-3 gap-2 p-3 text-sm" data-testid="delegation-card">
      <div className="flex flex-wrap items-center gap-2">
        {agent && <AgentAvatar agent={agent} size="xs" />}
        <span className="font-medium">{agent?.name ?? task.agentId}</span>
        {status === 'running' && <Loader2 className="size-3.5 animate-spin text-muted-foreground" aria-hidden />}
        <span className="text-xs text-muted-foreground">{STATUS_LABELS[status]}</span>
      </div>
      <p className="max-h-40 overflow-auto whitespace-pre-wrap break-words text-xs text-muted-foreground">{task.task}</p>
      {pendingId && (
        <div className="flex gap-2">
          <Button size="sm" variant="outline" disabled={busy} onClick={() => void review('reject')}>拒绝</Button>
          <Button size="sm" disabled={busy} onClick={() => void review('approve')}>批准任务</Button>
        </div>
      )}
      {(reviewError || error) && <p role="alert" className="text-xs text-destructive">{reviewError ?? error}</p>}
      {result?.feedback && <p className="whitespace-pre-wrap text-xs text-muted-foreground">{result.feedback}</p>}
      {(result?.summary || !!result?.artifactIds?.length || childMessages.length > 0) && (
        <details className="border-t border-border pt-2">
          <summary className="cursor-pointer text-xs font-medium">执行详情</summary>
          <div className="mt-2 space-y-3">
            {childMessages.length > 0
              ? childMessages.map((child) => (
                  <PartList key={child.id} parts={child.parts} conversationId={message.conversationId} />
                ))
              : result?.summary && <PartList parts={[{ type: 'text', content: result.summary }]} conversationId={message.conversationId} />}
            {!!result?.artifactIds?.length && (
              <PartList
                parts={result.artifactIds.map((artifactId) => ({ type: 'artifact_ref', artifactId }))}
                conversationId={message.conversationId}
              />
            )}
          </div>
        </details>
      )}
    </Card>
  )
}

export const DispatchPlanCard = memo(DispatchPlanCardImpl)
DispatchPlanCard.displayName = 'DispatchPlanCard'
