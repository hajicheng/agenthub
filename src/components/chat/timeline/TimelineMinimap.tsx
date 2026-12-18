'use client'

import { Star } from 'lucide-react'
import { memo, useEffect, useMemo, useRef, useState, type RefObject } from 'react'

import { buildMinimapTurns } from '@/components/chat/timeline/minimap-turns'
import type { MessageRow } from '@/db/schema'
import { cn } from '@/lib/utils'
import { useAppStore } from '@/stores/app-store'

const MIN_CONTAINER_WIDTH_PX = 920
const MIN_TURNS_TO_SHOW = 4

function barWidthClass(distance: number | null, active: boolean): string {
  if (distance === 0) return 'w-7'
  if (distance === 1) return 'w-5'
  if (distance === 2) return 'w-4'
  return active ? 'w-5' : 'w-3'
}

/** 宽屏（≥920px）且 ≥4 轮对话时显示于左侧留白区的鱼眼时间线导航小地图 */
export const TimelineMinimap = memo(function TimelineMinimap({
  conversationId,
  messages,
  viewportRef,
}: {
  conversationId: string
  messages: MessageRow[]
  viewportRef: RefObject<HTMLDivElement | null>
}) {
  const bookmarkedList = useAppStore((s) => s.conversations[conversationId]?.bookmarkedMessageIds)
  const highlightMessage = useAppStore((s) => s.highlightMessage)
  const [wideEnough, setWideEnough] = useState(false)
  const [activeId, setActiveId] = useState<string | null>(null)
  const [hoveredIndex, setHoveredIndex] = useState<number | null>(null)
  const [previewTop, setPreviewTop] = useState(0)
  const trackRef = useRef<HTMLDivElement>(null)

  const bookmarkedIds = useMemo(() => new Set(bookmarkedList ?? []), [bookmarkedList])
  const turns = useMemo(() => buildMinimapTurns(messages, bookmarkedIds), [messages, bookmarkedIds])
  const visible = wideEnough && turns.length >= MIN_TURNS_TO_SHOW

  const hasMessages = messages.length > 0

  useEffect(() => {
    const viewport = viewportRef.current
    if (!viewport) return
    const observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width ?? viewport.clientWidth
      setWideEnough(width >= MIN_CONTAINER_WIDTH_PX)
    })
    observer.observe(viewport)
    return () => observer.disconnect()
  }, [viewportRef, hasMessages])

  useEffect(() => {
    if (!visible) return
    const viewport = viewportRef.current
    if (!viewport) return

    let frame: number | null = null
    const computeActive = () => {
      frame = null
      const atBottom = viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight <= 24
      if (atBottom && turns.length > 0) {
        setActiveId(turns[turns.length - 1].id)
        return
      }
      const rect = viewport.getBoundingClientRect()
      const anchorY = rect.top + rect.height * 0.32
      let bestId = turns[0]?.id ?? null
      let bestDistance = Number.POSITIVE_INFINITY
      for (const turn of turns) {
        const el = document.getElementById(`message-${turn.id}`)
        if (!el) continue
        const top = el.getBoundingClientRect().top
        const distance = Math.abs(top - anchorY)
        if (distance < bestDistance) {
          bestDistance = distance
          bestId = turn.id
        }
      }
      setActiveId(bestId)
    }

    const onScroll = () => {
      if (frame !== null) return
      frame = window.requestAnimationFrame(computeActive)
    }

    frame = window.requestAnimationFrame(computeActive)
    viewport.addEventListener('scroll', onScroll, { passive: true })
    return () => {
      viewport.removeEventListener('scroll', onScroll)
      if (frame !== null) window.cancelAnimationFrame(frame)
    }
  }, [turns, viewportRef, visible])

  if (!visible) return null

  const hoveredTurn = hoveredIndex !== null ? turns[hoveredIndex] : null

  const jumpTo = (id: string) => {
    const el = document.getElementById(`message-${id}`)
    if (!el) return
    el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    highlightMessage(id)
    setActiveId(id)
  }

  const updatePreviewPosition = (el: HTMLElement) => {
    const trackRect = trackRef.current?.getBoundingClientRect()
    if (!trackRect) return
    const btnRect = el.getBoundingClientRect()
    const raw = btnRect.top - trackRect.top + btnRect.height / 2
    setPreviewTop(Math.min(Math.max(48, raw), Math.max(48, trackRect.height - 48)))
  }

  return (
    <aside
      aria-label="对话时间线导航"
      onMouseLeave={() => setHoveredIndex(null)}
      className="pointer-events-auto absolute left-3 top-1/2 z-10 -translate-y-1/2 select-none"
    >
      <div
        ref={trackRef}
        className="flex max-h-[58vh] flex-col gap-0.5 overflow-y-auto py-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
      >
        {turns.map((turn, index) => {
          const isActive = turn.id === activeId
          const distance = hoveredIndex === null ? null : Math.abs(hoveredIndex - index)
          return (
            <button
              key={turn.id}
              type="button"
              aria-label={`跳转到第 ${turn.index} 轮：${turn.userPreview}`}
              onMouseEnter={(e) => {
                setHoveredIndex(index)
                updatePreviewPosition(e.currentTarget)
              }}
              onFocus={(e) => {
                setHoveredIndex(index)
                updatePreviewPosition(e.currentTarget)
              }}
              onBlur={() => setHoveredIndex(null)}
              onClick={() => jumpTo(turn.id)}
              className="group flex h-3.5 items-center gap-1.5 pr-2 text-left focus-visible:outline-none"
            >
              <span
                className={cn(
                  'size-1 shrink-0 rounded-full transition-opacity',
                  turn.starred ? 'bg-amber-400 opacity-100' : 'opacity-0',
                )}
              />
              <span
                className={cn(
                  'h-[2px] rounded-full transition-all duration-150',
                  barWidthClass(distance, isActive),
                  distance === 0
                    ? 'bg-primary'
                    : isActive
                      ? 'bg-foreground/75'
                      : 'bg-muted-foreground/35 group-hover:bg-foreground/55',
                )}
              />
            </button>
          )
        })}
      </div>

      {hoveredTurn && (
        <div
          style={{ top: `${previewTop}px` }}
          className="surface-glass pointer-events-none absolute left-full ml-2 w-64 -translate-y-1/2 rounded-xl border border-border-subtle p-2.5 text-xs shadow-md animate-in fade-in duration-100"
        >
          <div className="mb-1 flex items-center justify-between gap-2 text-[10px] text-muted-foreground tabular-nums">
            <span className="font-mono font-medium">#{hoveredTurn.index}</span>
            <span className="flex items-center gap-1">
              {hoveredTurn.starred && <Star className="size-3 fill-amber-400 text-amber-500" />}
              {new Date(hoveredTurn.createdAt).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })}
            </span>
          </div>
          <p className="line-clamp-2 font-medium leading-snug text-foreground">
            {hoveredTurn.userPreview}
          </p>
          {hoveredTurn.agentPreview && (
            <p className="mt-1 line-clamp-2 leading-snug text-muted-foreground">
              {hoveredTurn.agentPreview}
            </p>
          )}
        </div>
      )}
    </aside>
  )
})
