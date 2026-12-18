'use client'

import { Brain } from 'lucide-react'
import { memo, useState } from 'react'

import { useElapsedSeconds } from '@/components/chat/work-log/use-elapsed-seconds'
import { Accordion, WorkLogRow } from '@/components/chat/work-log/WorkLogRow'
import { formatDurationShort, formatElapsed } from '@/lib/tool-summary'

const PREVIEW_TAIL_CHARS = 400

// 只扫描尾部，避免上万字思考内容每次流式更新都整段 split
function latestThinkingLine(content: string): string {
  const lines = content.slice(-PREVIEW_TAIL_CHARS).split('\n')
  for (let i = lines.length - 1; i >= 0; i--) {
    const line = lines[i].trim()
    if (line) return line
  }
  return ''
}

/** 流式时单行流光 + 计时 + 最新思考预览；完成后收口为「已思考 Ns」，展开为带竖线的安静文本 */
export const ThinkingRow = memo(function ThinkingRow({ content, streaming }: {
  content: string
  streaming: boolean
}) {
  const [open, setOpen] = useState(false)
  const elapsed = useElapsedSeconds(streaming)
  if (!content) return null

  return (
    <WorkLogRow
      icon={<Brain />}
      label={streaming ? '思考中' : elapsed > 0 ? `已思考 ${formatDurationShort(elapsed)}` : '已思考'}
      running={streaming}
      trailing={streaming ? formatElapsed(elapsed) : undefined}
      expandable
      open={open}
      onToggle={() => setOpen((v) => !v)}
      title={open ? '收起思考过程' : '展开思考过程'}
    >
      {streaming && !open && (
        <p className="truncate pb-0.5 pl-7 pr-2 text-xs text-muted-foreground/70">{latestThinkingLine(content)}</p>
      )}
      <Accordion open={open} className="pb-1.5 pl-7 pr-1 pt-1">
        <div className="max-h-80 overflow-auto whitespace-pre-wrap border-l-2 border-border/60 pl-3 text-xs leading-relaxed text-muted-foreground">
          {content}
        </div>
      </Accordion>
    </WorkLogRow>
  )
})
