'use client'

import { Check, Copy } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import { cn } from '@/lib/utils'

/** 工具入参/返回/命令输出的统一安静代码块：浅底细边，右上角复制 */
export function LogBlock({ label, content, tone = 'neutral', meta, maxHeightClassName = 'max-h-72' }: {
  label: string
  content: string
  tone?: 'neutral' | 'error'
  meta?: string
  maxHeightClassName?: string
}) {
  const [copied, setCopied] = useState(false)
  const resetTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => () => {
    if (resetTimer.current) clearTimeout(resetTimer.current)
  }, [])

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(content)
      setCopied(true)
      if (resetTimer.current) clearTimeout(resetTimer.current)
      resetTimer.current = setTimeout(() => setCopied(false), 1500)
    } catch {
      // 剪贴板不可用（非安全上下文等）时静默：复制属辅助功能
    }
  }

  return (
    <div className={cn(
      'min-w-0 overflow-hidden rounded-md border bg-muted/40',
      tone === 'error' ? 'border-destructive/30 bg-destructive/5' : 'border-border/60',
    )}>
      <div className="flex min-w-0 items-center gap-2 px-2.5 pt-1 text-[10px] text-muted-foreground">
        <span className="shrink-0 font-medium">{label}</span>
        {meta && <span className="min-w-0 truncate font-mono text-muted-foreground/70">{meta}</span>}
        <button
          type="button"
          onClick={() => void copy()}
          title={`复制${label}`}
          className="ml-auto inline-flex shrink-0 items-center gap-1 rounded px-1 py-0.5 transition-colors hover:bg-accent hover:text-foreground"
        >
          {copied ? <Check className="size-3" /> : <Copy className="size-3" />}
          {copied ? '已复制' : '复制'}
        </button>
      </div>
      <pre className={cn(
        'min-w-0 max-w-full overflow-auto px-2.5 pb-2 pt-1 font-mono text-[11px] leading-relaxed whitespace-pre-wrap break-words [overflow-wrap:anywhere]',
        maxHeightClassName,
        tone === 'error' && 'text-destructive/90',
      )}>
        <code>{content}</code>
      </pre>
    </div>
  )
}
