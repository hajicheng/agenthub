'use client'

import { AlertTriangle, Square, Workflow } from 'lucide-react'
import { useShallow } from 'zustand/react/shallow'

import { ComposerApprovalBanner, useUnifiedApprovals } from '@/components/chat/composer/ComposerApprovalBanner'
import { ComposerAskUserBanner, useComposerPendingQuestions } from '@/components/chat/composer/ComposerAskUserBanner'
import { ComposerBannerItem, ComposerBannerStackShell } from '@/components/chat/composer/ComposerBanner'
import { ComposerQueueBanner, useComposerQueueState } from '@/components/chat/composer/ComposerQueueBanner'
import { GUARDRAIL_LABELS } from '@/components/RuntimeControls'
import { Button } from '@/components/ui/button'
import type { AgentRow } from '@/db/schema'
import type { GuardrailKind, QueuedRunInput } from '@/shared/types'
import { useAppStore } from '@/stores/app-store'

export interface ComposerBannerStackProps {
  conversationId: string
  sendError: string | null
  wrongAgent: boolean
  mentionTarget: AgentRow | undefined
  workflowMode: boolean
  activeWorkflowRunId: string | null
  cancellingWorkflow: boolean
  onCancelWorkflow: () => void
  restoreQueueItems: (items: QueuedRunInput[]) => Promise<void>
  restoredQueueIds: string[]
}

/** 统一顶部吸附 Banner 栈：按优先级收敛护栏/告警、待审批、待答问题与运行队列 */
export function ComposerBannerStack({
  conversationId,
  sendError,
  wrongAgent,
  mentionTarget,
  workflowMode,
  activeWorkflowRunId,
  cancellingWorkflow,
  onCancelWorkflow,
  restoreQueueItems,
  restoredQueueIds,
}: ComposerBannerStackProps) {
  const liveNotices = useAppStore(useShallow((s) => s.guardrailsByConv[conversationId] ?? []))
  const caps = useAppStore(useShallow((s) => Object.values(s.runsByConv[conversationId] ?? {}).filter(
    (run) => !run.parentRunId && (run.stopReason === 'loop_capped' || run.stopReason === 'budget_capped'),
  )))

  const guardrailNotices: Array<{ runId: string; kind: GuardrailKind }> = [...liveNotices]
  for (const run of caps) {
    const kind = run.stopReason
    if ((kind === 'loop_capped' || kind === 'budget_capped')
      && !guardrailNotices.some((notice) => notice.runId === run.id && notice.kind === kind)) {
      guardrailNotices.push({ runId: run.id, kind })
    }
  }

  const approvals = useUnifiedApprovals(conversationId)
  const { pending: pendingQuestions, answeredByAgent } = useComposerPendingQuestions(conversationId)
  const { items: queueItems, runs: queueRuns } = useComposerQueueState(conversationId, restoredQueueIds)

  const hasAlerts = Boolean(
    guardrailNotices.length
    || sendError
    || wrongAgent
    || mentionTarget
    || (workflowMode && activeWorkflowRunId),
  )
  const hasAny = hasAlerts
    || approvals.length > 0
    || pendingQuestions.length > 0
    || answeredByAgent
    || queueItems.length > 0
    || queueRuns.length > 0

  if (!hasAny) return null

  return (
    <ComposerBannerStackShell>
      {guardrailNotices.length > 0 && (
        <ComposerBannerItem tone="warning" className="space-y-1">
          {guardrailNotices.map(({ runId, kind }) => (
            <p key={`${runId}-${kind}`} role="status" className="flex items-center gap-1.5 text-amber-800 dark:text-amber-300">
              <AlertTriangle className="size-3.5 shrink-0" />
              <span>{GUARDRAIL_LABELS[kind]}</span>
            </p>
          ))}
        </ComposerBannerItem>
      )}

      {wrongAgent ? (
        <ComposerBannerItem tone="danger">
          <p role="alert" className="text-destructive">请先等待或停止当前回复后再 @ 其他 Agent</p>
        </ComposerBannerItem>
      ) : mentionTarget && (
        <ComposerBannerItem tone="info">
          <p role="status" className="text-primary">
            本次将直连 {mentionTarget.name} 回复{workflowMode ? '（跳过编排，下条恢复）' : ''}
          </p>
        </ComposerBannerItem>
      )}

      {workflowMode && activeWorkflowRunId && (
        <ComposerBannerItem tone="info" className="flex items-center justify-between gap-2">
          <span role="status" className="flex min-w-0 items-center gap-1.5 text-muted-foreground">
            <Workflow className="size-3.5 shrink-0 text-primary" />
            <span className="truncate">
              {mentionTarget ? '编排仍在运行' : '编排正在运行，可 @Agent 直连、停止编排或切回普通对话'}
            </span>
          </span>
          <Button size="xs" variant="destructive" disabled={cancellingWorkflow} onClick={onCancelWorkflow}>
            <Square className="size-3" />
            {cancellingWorkflow ? '正在停止…' : '停止编排'}
          </Button>
        </ComposerBannerItem>
      )}

      {sendError && (
        <ComposerBannerItem tone="danger">
          <p role="alert" className="text-destructive">{sendError}</p>
        </ComposerBannerItem>
      )}

      <ComposerApprovalBanner conversationId={conversationId} items={approvals} />
      <ComposerAskUserBanner conversationId={conversationId} pending={pendingQuestions} answeredByAgent={answeredByAgent} />
      <ComposerQueueBanner conversationId={conversationId} items={queueItems} runs={queueRuns} restore={restoreQueueItems} />
    </ComposerBannerStackShell>
  )
}
