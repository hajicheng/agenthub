'use client'

import {
  BaseEdge,
  EdgeLabelRenderer,
  getBezierPath,
  useViewport,
  type EdgeProps,
} from '@xyflow/react'
import { X } from 'lucide-react'
import { memo, useState } from 'react'

import { useWorkflowStore, type WorkflowEdge } from '@/stores/workflow-store'

export const WorkflowEdgeComponent = memo(function WorkflowEdgeComponent({
  id,
  sourceX,
  sourceY,
  target,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  selected,
  data,
}: EdgeProps<WorkflowEdge>) {
  const { zoom } = useViewport()
  const deleteEdge = useWorkflowStore((s) => s.deleteEdge)
  const targetRunning = useWorkflowStore((s) =>
    s.runtime?.nodeRuns.some((item) => item.node_id === target && item.status === 'running'))
  const [hovered, setHovered] = useState(false)

  const [edgePath, labelX, labelY] = getBezierPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
  })

  const strokeWidth = Math.min(Math.max(1.4 * Math.sqrt(zoom), 1), 2.6)
  const active = Boolean(selected || hovered)
  const label = data?.label

  return (
    <g
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      className="workflow-edge-group"
    >
      {/* 宽透明命中区，方便悬停与选中细连线 */}
      <path d={edgePath} fill="none" stroke="transparent" strokeWidth={18} />

      <BaseEdge
        id={id}
        path={edgePath}
        style={{
          stroke: targetRunning ? '#c084fc' : active ? '#c084fc' : '#5b5b66',
          strokeWidth: active ? strokeWidth * 1.35 : strokeWidth,
          transition: 'stroke 150ms ease, stroke-width 150ms ease',
        }}
      />

      {/* 流光虚线脉冲（呼应 mvland-web 的 FlowTrailPath 能量流视觉） */}
      {targetRunning && <path
        d={edgePath}
        fill="none"
        stroke={active ? '#f0abfc' : '#a855f7'}
        strokeOpacity={active ? 0.9 : 0.45}
        strokeWidth={strokeWidth * 1.2}
        strokeDasharray="6 18"
        strokeLinecap="round"
        className="workflow-edge-pulse pointer-events-none"
      />}

      <EdgeLabelRenderer>
        {(label || active) && (
          <div
            style={{
              position: 'absolute',
              transform: `translate(-50%, -50%) translate(${labelX}px,${labelY}px)`,
              pointerEvents: 'all',
              zIndex: active ? 1002 : 10,
            }}
            className="nodrag nopan nokey flex items-center gap-1"
            onMouseEnter={() => setHovered(true)}
            onMouseLeave={() => setHovered(false)}
          >
            {label && (
              <span className="rounded-full border border-white/10 bg-[#18181c]/90 px-2 py-0.5 text-[10px] font-medium text-white/80 shadow-md backdrop-blur-md">
                {label}
              </span>
            )}
            {active && (
              <button
                type="button"
                aria-label="删除连线"
                onPointerDown={(e) => e.stopPropagation()}
                onMouseDown={(e) => e.stopPropagation()}
                onClick={(e) => {
                  e.stopPropagation()
                  deleteEdge(id)
                }}
                title="删除连线"
                className="flex size-5 cursor-pointer items-center justify-center rounded-full border border-white/15 bg-[#1b1b20] text-white/75 shadow-md transition hover:border-red-400/50 hover:bg-red-500/20 hover:text-red-300"
              >
                <X className="size-3" />
              </button>
            )}
          </div>
        )}
      </EdgeLabelRenderer>
    </g>
  )
})
