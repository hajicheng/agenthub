'use client'

import { ListChecks } from 'lucide-react'
import { memo, useState } from 'react'

import { ToolLogItem } from '@/components/chat/work-log/ToolLogRow'
import { isBashAttentionResult, toolState, type ToolCompletion } from '@/components/chat/work-log/tool-values'
import { Accordion, WorkLogRow } from '@/components/chat/work-log/WorkLogRow'
import { isBashToolName } from '@/lib/tool-display'
import { describeToolGroup, summarizeTool } from '@/lib/tool-summary'
import type { MessagePart } from '@/shared/types'

type ToolUse = Extract<MessagePart, { type: 'tool_use' }>

/** 连续工具调用：单行安静折叠头，展开后为带滚动渐隐的缩进列表 */
export const WorkGroup = memo(function WorkGroup({ tools, conversationId, resultByCallId }: {
  tools: Array<{ part: ToolUse; index: number }>
  conversationId: string
  resultByCallId: Map<string, ToolCompletion>
}) {
  const [userOpen, setUserOpen] = useState<boolean | null>(null)
  const states = tools.map((t) => toolState(resultByCallId.get(t.part.callId)))
  const running = states.filter((s) => s === 'running').length
  const failed = states.filter((s) => s === 'error').length
  const hasAttentionBash = tools.some((t) => {
    if (!isBashToolName(t.part.toolName)) return false
    const completion = resultByCallId.get(t.part.callId)
    return !completion || isBashAttentionResult(completion)
  })
  const open = userOpen ?? hasAttentionBash
  const categories = tools.map((t) => summarizeTool({ toolName: t.part.toolName, args: t.part.args, state: 'success' }).category)

  return (
    <WorkLogRow
      icon={<ListChecks />}
      label={running > 0 ? '正在执行' : '已执行'}
      target={`${tools.length} 项操作（${describeToolGroup(categories)}）`}
      running={running > 0}
      error={failed > 0}
      trailing={failed > 0 ? <span className="text-destructive">失败 {failed}</span> : undefined}
      expandable
      open={open}
      onToggle={() => setUserOpen(!open)}
      title={open ? '收起工具调用' : '展开工具调用'}
    >
      <Accordion open={open}>
        <div className="work-scroll-fade ml-[11px] max-h-72 overflow-y-auto border-l border-border/60 py-2 pl-1.5">
          {tools.map((t) => (
            <ToolLogItem
              key={t.index}
              toolName={t.part.toolName}
              args={t.part.args}
              callId={t.part.callId}
              conversationId={conversationId}
              completion={resultByCallId.get(t.part.callId)}
            />
          ))}
        </div>
      </Accordion>
    </WorkLogRow>
  )
})
