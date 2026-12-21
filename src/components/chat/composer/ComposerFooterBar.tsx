'use client'

import { ChevronDown, Paperclip, Workflow, Zap } from 'lucide-react'

import { ComposerWorkspaceControl } from '@/components/chat/composer/ComposerWorkspaceControl'
import { ComposerApprovalModeControl } from '@/components/chat/composer/ComposerApprovalModeControl'
import { ComposerModelControls } from '@/components/chat/composer/ComposerModelControls'
import { ComposerPrimaryActions, type ComposerPrimaryActionsProps } from '@/components/chat/composer/ComposerPrimaryActions'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import type { AgentRow, ConversationWithMeta } from '@/db/schema'
import type { MessageDispatchMode } from '@/lib/api'
import type { QueueMode } from '@/shared/types'

export const PROTECTED_SEND_MODES: Record<QueueMode, { label: string; detail: string }> = {
  follow_up: { label: '排队执行', detail: '当前任务结束后再执行' },
  steer: { label: '调整当前任务', detail: '在当前工具批次结束后插话纠偏' },
}

export interface ComposerFooterBarProps {
  conversation: ConversationWithMeta | undefined
  workspaceBusy: boolean
  onSwitchingWorkspace: (busy: boolean) => void
  sending: boolean
  planReviewActive: boolean
  hasPendingPlan: boolean
  onTogglePlanReview: () => void
  onPickFiles: () => void
  boundWorkflowId: string | null
  workflowLabel: string
  dispatchMode: MessageDispatchMode
  onDispatchModeChange: (mode: MessageDispatchMode) => void
  onOpenWorkflowCanvas: () => void
  mentionedAgent?: AgentRow
  showQueueModeControl: boolean
  queueMode: QueueMode
  onQueueModeChange: (mode: QueueMode) => void
  onPolicyError: (message: string | null) => void
  primaryActions: ComposerPrimaryActionsProps
}

/** 悬浮 Composer 底部左右分离控制栏 */
export function ComposerFooterBar({
  conversation,
  workspaceBusy,
  onSwitchingWorkspace,
  sending,
  planReviewActive,
  hasPendingPlan,
  onTogglePlanReview,
  onPickFiles,
  boundWorkflowId,
  workflowLabel,
  dispatchMode,
  onDispatchModeChange,
  onOpenWorkflowCanvas,
  mentionedAgent,
  showQueueModeControl,
  queueMode,
  onQueueModeChange,
  onPolicyError,
  primaryActions,
}: ComposerFooterBarProps) {
  const workflowMode = dispatchMode === 'workflow'

  return (
    <div className="flex items-center justify-between gap-2 px-2.5 pb-2 pt-1">
      <div className="flex min-w-0 flex-wrap items-center gap-0.5">
        <Button
          type="button"
          size="icon-xs"
          variant="ghost"
          onClick={onPickFiles}
          disabled={sending || planReviewActive}
          title="附件 / 图片"
          className="size-7 rounded-full text-muted-foreground hover:text-foreground"
        >
          <Paperclip className="size-4" />
        </Button>

        {conversation && (
          <>
            <ComposerWorkspaceControl
              key={conversation.id}
              conversation={conversation}
              disabled={workspaceBusy || sending || primaryActions.isRunning || hasPendingPlan}
              onBusy={onSwitchingWorkspace}
              onError={onPolicyError}
            />
            <ComposerApprovalModeControl conversation={conversation} onError={onPolicyError} />
          </>
        )}

        {boundWorkflowId && (
          <DropdownMenu modal={false}>
            <DropdownMenuTrigger
              render={
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  className={
                    workflowMode
                      ? 'h-7 rounded-full bg-primary/10 px-2.5 text-xs text-primary hover:bg-primary/15'
                      : 'h-7 rounded-full px-2 text-xs text-muted-foreground hover:text-foreground'
                  }
                />
              }
            >
              {workflowMode && <Workflow className="size-3.5" />}
              <span className="max-w-[24vw] truncate sm:max-w-36">
                {workflowMode ? `编排: ${workflowLabel}` : '普通对话'}
              </span>
              <ChevronDown className="size-3 opacity-60" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start" side="top" className="w-72">
              <DropdownMenuRadioGroup
                value={dispatchMode}
                onValueChange={(mode) => onDispatchModeChange(mode as MessageDispatchMode)}
              >
                <DropdownMenuRadioItem value="workflow" closeOnClick>
                  <span className="grid gap-0.5">
                    按编排执行（默认）
                    <span className="text-xs text-muted-foreground">发送消息后直接按画布编排运行</span>
                  </span>
                </DropdownMenuRadioItem>
                <DropdownMenuRadioItem value="chat" closeOnClick>
                  <span className="grid gap-0.5">
                    普通对话
                    <span className="text-xs text-muted-foreground">仅在本会话内按普通聊天发送，不解绑工作流</span>
                  </span>
                </DropdownMenuRadioItem>
              </DropdownMenuRadioGroup>
              <DropdownMenuSeparator />
              <DropdownMenuItem onClick={onOpenWorkflowCanvas}>在画布中查看/编辑</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        )}

        {conversation && (
          <ComposerModelControls
            conversation={conversation}
            workflowMode={workflowMode}
            boundWorkflowId={boundWorkflowId}
            mentionedAgent={mentionedAgent}
            disabled={sending || planReviewActive}
            onError={onPolicyError}
          />
        )}

        {!workflowMode && hasPendingPlan && (
          <Button
            type="button"
            variant="ghost"
            size="xs"
            aria-pressed={planReviewActive}
            onClick={onTogglePlanReview}
            className="h-7 rounded-full px-2 text-xs"
          >
            {planReviewActive ? '取消修改' : '修改委派计划'}
          </Button>
        )}

        {showQueueModeControl && (
          <DropdownMenu modal={false}>
            <DropdownMenuTrigger
              render={
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  aria-label="运行中发送方式"
                  className="h-7 rounded-full px-2 text-xs text-muted-foreground hover:text-foreground"
                />
              }
            >
              <Zap className="size-3.5" />
              <span>{PROTECTED_SEND_MODES[queueMode].label}</span>
              <ChevronDown className="size-3 opacity-60" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start" side="top" className="w-64">
              <DropdownMenuRadioGroup value={queueMode} onValueChange={(mode) => onQueueModeChange(mode as QueueMode)}>
                {(Object.keys(PROTECTED_SEND_MODES) as QueueMode[]).map((mode) => (
                  <DropdownMenuRadioItem key={mode} value={mode} closeOnClick className="min-h-11">
                    <span className="grid gap-0.5">
                      <span>{PROTECTED_SEND_MODES[mode].label}</span>
                      <span className="text-xs text-muted-foreground">{PROTECTED_SEND_MODES[mode].detail}</span>
                    </span>
                  </DropdownMenuRadioItem>
                ))}
              </DropdownMenuRadioGroup>
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>

      <ComposerPrimaryActions {...primaryActions} />
    </div>
  )
}
