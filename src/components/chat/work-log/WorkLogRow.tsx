'use client'

import { ChevronRight } from 'lucide-react'
import { useState, type ReactNode } from 'react'

import { cn } from '@/lib/utils'

/** CSS Grid 0fr→1fr 展开；首次展开前不挂载 children，收起后保留以完成过渡 */
export function Accordion({ open, children, className }: {
  open: boolean
  children: ReactNode
  className?: string
}) {
  const [mounted, setMounted] = useState(open)
  if (open && !mounted) setMounted(true)
  return (
    <div className="accordion-expand" data-open={open} inert={!open}>
      <div>{mounted && <div className={className}>{children}</div>}</div>
    </div>
  )
}

export interface WorkLogRowProps {
  icon: ReactNode
  label: string
  target?: string
  detail?: string
  running?: boolean
  error?: boolean
  trailing?: ReactNode
  expandable?: boolean
  open?: boolean
  onToggle?: () => void
  title?: string
  children?: ReactNode
}

/** 无边框单行活动日志：图标 + 语义动词 + 目标；运行中整行流光，失败仅图标标红 */
export function WorkLogRow({
  icon, label, target, detail, running, error, trailing, expandable, open = false, onToggle, title, children,
}: WorkLogRowProps) {
  const text = (
    <span className="flex min-w-0 flex-1 items-baseline gap-1.5">
      {running ? (
        <span className="live-tool-shine min-w-0 truncate text-secondary-label">
          {target ? `${label} ${target}` : label}
        </span>
      ) : (
        <>
          <span className="shrink-0 text-secondary-label">{label}</span>
          {target && <span className="min-w-0 truncate font-mono text-[11.5px] text-foreground/75">{target}</span>}
        </>
      )}
      {detail && <span className="shrink-0 text-[11px] text-muted-foreground/70">{detail}</span>}
    </span>
  )
  const head = (
    <>
      <span className={cn('flex size-4 shrink-0 items-center justify-center [&_svg]:size-3.5', error ? 'text-destructive' : 'text-icon-muted')}>
        {icon}
      </span>
      {text}
      {trailing && <span className="flex shrink-0 items-center gap-1.5 text-[11px] tabular-nums text-muted-foreground/80">{trailing}</span>}
      {expandable && (
        <ChevronRight className={cn('size-3 shrink-0 text-muted-foreground/60 transition-transform', open && 'rotate-90')} />
      )}
    </>
  )
  const rowClass = 'flex min-h-6 w-full min-w-0 items-center gap-2 rounded-md px-1.5 py-0.5 text-left text-xs'

  return (
    <div className="min-w-0">
      {expandable ? (
        <button
          type="button"
          title={title}
          aria-expanded={open}
          onClick={onToggle}
          className={cn(rowClass, 'transition-colors hover:bg-accent/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50')}
        >
          {head}
        </button>
      ) : (
        <div title={title} className={rowClass}>{head}</div>
      )}
      {children}
    </div>
  )
}
