'use client'

import { memo, useState } from 'react'

import { BashLiveOutput } from '@/components/bash-live-output'
import { LogBlock } from '@/components/chat/work-log/LogBlock'
import { toolIcon } from '@/components/chat/work-log/tool-icons'
import {
  extractBashResult, extractCommand, formatToolValue, isPlainRecord, omitCommand, toolState, type ToolCompletion,
} from '@/components/chat/work-log/tool-values'
import { useElapsedSeconds } from '@/components/chat/work-log/use-elapsed-seconds'
import { Accordion, WorkLogRow } from '@/components/chat/work-log/WorkLogRow'
import { cn } from '@/lib/utils'
import { formatDurationShort, formatElapsed, summarizeTool } from '@/lib/tool-summary'
import { useAppStore } from '@/stores/app-store'

/** Bash 统一紧凑行：`$ cmd` + 退出码/计时；运行中与失败自动展开，成功后折叠为摘要行 */
export const CommandLogRow = memo(function CommandLogRow({ toolName, args, callId, conversationId, completion }: {
  toolName: string
  args: unknown
  callId: string
  conversationId: string
  completion?: ToolCompletion
}) {
  const [userOpen, setUserOpen] = useState<boolean | null>(null)
  const liveElapsedMs = useAppStore((s) => s.liveToolOutputByCallId[callId]?.elapsedMs ?? 0)
  const state = toolState(completion)
  const command = extractCommand(args)
  const remainingArgs = command ? omitCommand(args) : args
  const bashResult = completion
    ? extractBashResult(completion.result)
      ?? (completion.isError && typeof completion.result === 'string' ? { output: completion.result } : null)
    : null
  const resultElapsedMs = completion && isPlainRecord(completion.result) && typeof completion.result.elapsedMs === 'number'
    ? completion.result.elapsedMs
    : undefined
  const failed = state === 'error' || Boolean(bashResult && ((bashResult.exitCode ?? 0) !== 0 || bashResult.timedOut))
  const open = userOpen ?? (state === 'running' || failed)
  const elapsed = useElapsedSeconds(state === 'running', liveElapsedMs)
  const summary = summarizeTool({ toolName, args, state })

  const durationLabel = resultElapsedMs !== undefined
    ? formatDurationShort(Math.round(resultElapsedMs / 1000))
    : undefined

  const exitBadge = (() => {
    if (state === 'running') return formatElapsed(elapsed)
    const statusNode = bashResult?.timedOut
      ? <span className="text-destructive">timeout</span>
      : typeof bashResult?.exitCode === 'number'
        ? <span className={cn(bashResult.exitCode !== 0 && 'text-destructive')}>exit {bashResult.exitCode}</span>
        : state === 'error'
          ? <span className="text-destructive">失败</span>
          : null
    if (!statusNode && !durationLabel) return undefined
    return (
      <>
        {statusNode}
        {durationLabel && <span>{durationLabel}</span>}
      </>
    )
  })()

  const meta = [bashResult?.truncated ? 'truncated' : null].filter(Boolean).join(' · ')

  return (
    <WorkLogRow
      icon={toolIcon('command')}
      label={summary.verb}
      target={summary.target ? `$ ${summary.target}` : undefined}
      running={state === 'running'}
      error={failed}
      trailing={exitBadge}
      expandable
      open={open}
      onToggle={() => setUserOpen(!open)}
      title={open ? '隐藏命令详情' : '展开命令详情'}
    >
      <Accordion open={open} className="space-y-1.5 pb-1 pl-7 pr-1 pt-1">
        {command && <LogBlock label="命令" content={command} maxHeightClassName="max-h-32" />}
        {bashResult && (
          <LogBlock
            label="输出"
            content={bashResult.output || '(无输出)'}
            meta={meta || undefined}
            tone={failed ? 'error' : 'neutral'}
            maxHeightClassName="max-h-60"
          />
        )}
        {remainingArgs !== null && remainingArgs !== undefined && (
          <LogBlock label="其他参数" content={formatToolValue(remainingArgs)} />
        )}
      </Accordion>
      <div className="pl-7 pr-1">
        <BashLiveOutput conversationId={conversationId} callId={callId} completion={completion} collapsed={!open} />
      </div>
    </WorkLogRow>
  )
})
