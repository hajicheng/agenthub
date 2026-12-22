'use client'

import { useReactFlow, useViewport } from '@xyflow/react'
import { Magnet, Maximize2, Minus, Plus } from 'lucide-react'

import { WORKFLOW_FIT_MAX_ZOOM } from '@/lib/workflow-viewport-cache'
import { useWorkflowStore } from '@/stores/workflow-store'
import { ToolIconButton, WorkflowToolbelt } from './workflow-toolbelt'

export function WorkflowControls() {
  const { zoomIn, zoomOut, zoomTo, fitView } = useReactFlow()
  const { zoom } = useViewport()
  const snapEnabled = useWorkflowStore((s) => s.snapEnabled)
  const toggleSnap = useWorkflowStore((s) => s.toggleSnap)

  const zoomLabel = `${Math.round(zoom * 100)}%`

  return (
    <WorkflowToolbelt>
      <ToolIconButton
        title="自适应视图"
        onClick={() => void fitView({ padding: 0.22, maxZoom: WORKFLOW_FIT_MAX_ZOOM, duration: 240 })}
      >
        <Maximize2 className="size-4" />
      </ToolIconButton>
      <ToolIconButton
        active={snapEnabled}
        onClick={toggleSnap}
        title={snapEnabled ? '关闭网格吸附' : '开启网格吸附'}
      >
        <Magnet className="size-4" />
      </ToolIconButton>
      <div className="mx-1 h-5 w-px bg-white/10" />
      <ToolIconButton title="缩小" onClick={() => void zoomOut({ duration: 160 })}>
        <Minus className="size-4" />
      </ToolIconButton>
      <button
        type="button"
        onClick={() => void zoomTo(1, { duration: 180 })}
        title="重置为 100%"
        className="h-8 min-w-[46px] rounded-xl px-1 text-xs font-medium tabular-nums text-white/75 transition hover:bg-white/10 hover:text-white"
      >
        {zoomLabel}
      </button>
      <ToolIconButton title="放大" onClick={() => void zoomIn({ duration: 160 })}>
        <Plus className="size-4" />
      </ToolIconButton>
    </WorkflowToolbelt>
  )
}
