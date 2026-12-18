'use client'

import { memo, useState } from 'react'

import { Accordion, WorkLogRow } from '@/components/chat/work-log/WorkLogRow'
import { LogBlock } from '@/components/chat/work-log/LogBlock'
import { toolIcon } from '@/components/chat/work-log/tool-icons'
import { formatToolValue, toolState, type ToolCompletion } from '@/components/chat/work-log/tool-values'
import { useElapsedSeconds } from '@/components/chat/work-log/use-elapsed-seconds'
import { CommandLogRow } from '@/components/chat/work-log/CommandLogRow'
import { isBashToolName } from '@/lib/tool-display'
import { formatElapsed, summarizeTool } from '@/lib/tool-summary'
import { useAppStore } from '@/stores/app-store'

export interface ToolLogItemProps {
  toolName: string
  args: unknown
  callId: string
  conversationId: string
  completion?: ToolCompletion
}

/** 单个工具调用：Bash 走 CommandLogRow，其余走通用 ToolLogRow */
export const ToolLogItem = memo(function ToolLogItem(props: ToolLogItemProps) {
  return isBashToolName(props.toolName) ? <CommandLogRow {...props} /> : <ToolLogRow {...props} />
})

const ToolLogRow = memo(function ToolLogRow({ toolName, args, callId, completion }: ToolLogItemProps) {
  const [userOpen, setUserOpen] = useState<boolean | null>(null)
  const agents = useAppStore((s) => s.agents)
  const state = toolState(completion)
  const summary = summarizeTool({
    toolName,
    args,
    state,
    result: completion?.result,
    resolveAgentName: (id) => agents[id]?.name,
  })
  const elapsed = useElapsedSeconds(state === 'running')
  const open = userOpen ?? false

  return (
    <WorkLogRow
      icon={toolIcon(summary.icon)}
      label={summary.verb}
      target={summary.target}
      detail={summary.detail}
      running={state === 'running'}
      error={state === 'error'}
      trailing={
        state === 'running'
          ? formatElapsed(elapsed)
          : state === 'error'
            ? <span className="text-destructive">失败</span>
            : undefined
      }
      expandable
      open={open}
      onToggle={() => setUserOpen(!open)}
      title={open ? '隐藏工具调用详情' : '展开工具调用详情'}
    >
      <Accordion open={open} className="space-y-1.5 pb-1.5 pl-7 pr-1 pt-1">
        {args !== null && args !== undefined && !(typeof args === 'object' && Object.keys(args as object).length === 0) && (
          <LogBlock label="参数" content={formatToolValue(args)} />
        )}
        {completion && (
          <LogBlock
            label={completion.isError ? '错误' : '返回'}
            content={formatToolValue(completion.result)}
            tone={completion.isError ? 'error' : 'neutral'}
          />
        )}
        <div className="flex min-w-0 flex-wrap gap-x-2 gap-y-1 font-mono text-[10px] text-muted-foreground/70">
          <span>{toolName}</span>
          <span>{callId}</span>
        </div>
      </Accordion>
    </WorkLogRow>
  )
})
