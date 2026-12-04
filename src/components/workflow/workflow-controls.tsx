'use client'

import { MiniMap, useReactFlow, useViewport } from '@xyflow/react'
import { Magnet, Map as MapIcon, Maximize2, Minus, Plus } from 'lucide-react'

import { cn } from '@/lib/utils'
import { useWorkflowStore, type WorkflowNode } from '@/stores/workflow-store'

const GLASS_GROUP =
  'inline-flex h-10 items-center gap-1 rounded-[14px] border border-white/[0.06] bg-white/[0.08] px-1.5 shadow-[0_4px_40px_rgba(0,0,0,0.35)] backdrop-blur-2xl'

const GLASS_ICON_BTN =
  'inline-flex size-7 items-center justify-center rounded-[10px] text-white/80 transition hover:bg-white/12 hover:text-white'

export function WorkflowControls() {
  const { zoomIn, zoomOut, zoomTo, fitView } = useReactFlow()
  const { zoom } = useViewport()
  const snapEnabled = useWorkflowStore((s) => s.snapEnabled)
  const toggleSnap = useWorkflowStore((s) => s.toggleSnap)
  const miniMapOpen = useWorkflowStore((s) => s.miniMapOpen)
  const toggleMiniMap = useWorkflowStore((s) => s.toggleMiniMap)

  const zoomLabel = `${Math.round(zoom * 100)}%`

  return (
    <>
      {miniMapOpen && (
        <div className="nodrag nopan pointer-events-auto absolute right-5 bottom-[74px] z-30">
          <MiniMap
            pannable
            zoomable
            className="!static !m-0"
            maskColor="rgba(0, 0, 0, 0.55)"
            nodeColor={(node) => {
              const kind = (node as WorkflowNode).data?.kind
              if (kind === 'start') return '#34d399'
              if (kind === 'agent') return '#38bdf8'
              if (kind === 'condition') return '#fbbf24'
              return '#e879f9'
            }}
          />
        </div>
      )}

      <div className="nodrag nopan pointer-events-auto absolute right-5 bottom-6 z-30 flex items-center gap-2">
        <div className={GLASS_GROUP}>
          <button
            type="button"
            onClick={() => void zoomOut({ duration: 160 })}
            title="缩小"
            className={GLASS_ICON_BTN}
          >
            <Minus className="size-4" />
          </button>
          <button
            type="button"
            onClick={() => void zoomTo(1, { duration: 180 })}
            title="重置为 100%"
            className="inline-flex h-7 min-w-[46px] items-center justify-center rounded-[10px] px-1 text-xs font-medium tabular-nums text-white/80 transition hover:bg-white/12 hover:text-white"
          >
            {zoomLabel}
          </button>
          <button
            type="button"
            onClick={() => void zoomIn({ duration: 160 })}
            title="放大"
            className={GLASS_ICON_BTN}
          >
            <Plus className="size-4" />
          </button>
        </div>

        <div className={GLASS_GROUP}>
          <button
            type="button"
            onClick={() => void fitView({ padding: 0.22, duration: 240 })}
            title="自适应视图"
            className={GLASS_ICON_BTN}
          >
            <Maximize2 className="size-3.5" />
          </button>
          <button
            type="button"
            onClick={toggleSnap}
            title={snapEnabled ? '关闭网格吸附' : '开启网格吸附'}
            className={cn(GLASS_ICON_BTN, snapEnabled && 'bg-white/16 text-white')}
          >
            <Magnet className="size-3.5" />
          </button>
          <button
            type="button"
            onClick={toggleMiniMap}
            title="切换缩略图"
            className={cn(GLASS_ICON_BTN, miniMapOpen && 'bg-white/16 text-white')}
          >
            <MapIcon className="size-3.5" />
          </button>
        </div>
      </div>
    </>
  )
}
