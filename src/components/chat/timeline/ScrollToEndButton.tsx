'use client'

import { ArrowDown } from 'lucide-react'

/** 向上滚动离开底部后浮现的毛玻璃回底胶囊，流式输出时附带状态摘要 */
export function ScrollToEndButton({
  visible,
  streaming,
  onClick,
}: {
  visible: boolean
  streaming: boolean
  onClick: () => void
}) {
  if (!visible) return null

  return (
    <div className="pointer-events-none absolute inset-x-0 bottom-[calc(var(--composer-inset,0px)+10px)] z-20 flex justify-center">
      <button
        type="button"
        onClick={onClick}
        className="surface-glass pointer-events-auto inline-flex items-center gap-1.5 rounded-full border border-border-subtle px-3 py-1.5 text-xs font-medium text-foreground/85 transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50 animate-in fade-in slide-in-from-bottom-1 duration-150"
      >
        <ArrowDown className="size-3.5 shrink-0" />
        <span>回到底部</span>
        {streaming && (
          <>
            <span className="text-muted-foreground">·</span>
            <span className="inline-flex items-center gap-1 text-primary">
              <span className="size-1.5 animate-pulse rounded-full bg-primary" />
              正在回复…
            </span>
          </>
        )}
      </button>
    </div>
  )
}
