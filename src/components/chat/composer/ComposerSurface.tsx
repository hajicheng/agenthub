'use client'

import { createPortal } from 'react-dom'
import type { ReactNode } from 'react'

import { cn } from '@/lib/utils'

/** 悬浮毛玻璃 Composer 主卡外壳 + 顶部 3px 上下文微进度条（仅 >60% 时显现）+ 全区拖拽遮罩 */
export function ComposerSurface({
  contextPercent,
  draggingContainer,
  resizing = false,
  onStartResize,
  onResetResize,
  className,
  children,
}: {
  contextPercent?: number
  draggingContainer: HTMLElement | null
  resizing?: boolean
  onStartResize?: (event: React.PointerEvent) => void
  onResetResize?: () => void
  className?: string
  children: ReactNode
}) {
  const showMeter = typeof contextPercent === 'number' && contextPercent > 60
  const clamped = showMeter ? Math.min(100, Math.max(0, contextPercent)) : 0
  const gradientSize = clamped > 0 ? `${10000 / clamped}% 100%` : '100% 100%'

  return (
    <div
      className={cn(
        'relative z-10 shrink-0 rounded-2xl border border-border-subtle surface-glass',
        className,
      )}
    >
      {onStartResize && (
        <div
          role="separator"
          aria-orientation="horizontal"
          aria-label="调整输入框高度"
          title="拖拽调整输入区高度，双击恢复自动增高"
          onPointerDown={onStartResize}
          onDoubleClick={onResetResize}
          className="group absolute inset-x-6 top-0 z-20 flex h-2.5 cursor-ns-resize items-center justify-center touch-none"
        >
          <span
            className={cn(
              'h-[3px] w-8 rounded-full transition-colors duration-150',
              resizing
                ? 'bg-primary/70'
                : 'bg-transparent group-hover:bg-muted-foreground/40',
            )}
          />
        </div>
      )}

      {showMeter && (
        <div
          className="pointer-events-none h-[3px] w-full overflow-hidden rounded-t-2xl bg-border/40"
          title={`当前上下文占用约 ${Math.round(clamped)}%`}
        >
          <div
            className="h-full transition-all duration-300"
            style={{
              width: `${clamped}%`,
              backgroundImage: 'linear-gradient(90deg, var(--primary) 0%, #F59E0B 68%, #EF4444 100%)',
              backgroundSize: gradientSize,
            }}
          />
        </div>
      )}

      {children}

      {draggingContainer && createPortal(
        <div className="surface-glass pointer-events-none absolute inset-2 z-50 grid place-items-center rounded-2xl border-2 border-dashed border-primary text-sm font-medium text-primary">
          释放即可添加图片或文件
        </div>,
        draggingContainer,
      )}
    </div>
  )
}
