'use client'

import {
  getBezierPath,
  Position,
  useViewport,
  type ConnectionLineComponentProps,
} from '@xyflow/react'

const HANDLE_OVERLAP = 7

function offsetOrigin(x: number, y: number, position: Position) {
  switch (position) {
    case Position.Right:
      return { x: x + HANDLE_OVERLAP, y }
    case Position.Left:
      return { x: x - HANDLE_OVERLAP, y }
    case Position.Bottom:
      return { x, y: y + HANDLE_OVERLAP }
    case Position.Top:
      return { x, y: y - HANDLE_OVERLAP }
  }
}

export function WorkflowConnectionLine({
  fromX,
  fromY,
  toX,
  toY,
  fromPosition,
  toPosition,
}: ConnectionLineComponentProps) {
  const { zoom } = useViewport()
  const strokeWidth = Math.min(Math.max(1.4 * Math.sqrt(zoom), 1), 2.5)
  const origin = offsetOrigin(fromX, fromY, fromPosition)

  const [path] = getBezierPath({
    sourceX: origin.x,
    sourceY: origin.y,
    sourcePosition: fromPosition,
    targetX: toX,
    targetY: toY,
    targetPosition: toPosition,
  })

  return (
    <g>
      <path
        d={path}
        fill="none"
        stroke="#71717a"
        strokeWidth={strokeWidth}
        className="react-flow__edge-path"
      />
      <path
        d={path}
        fill="none"
        stroke="#e879f9"
        strokeWidth={strokeWidth * 1.4}
        strokeDasharray="6 14"
        strokeLinecap="round"
        className="workflow-edge-pulse"
      />
      <circle cx={toX} cy={toY} r={4} fill="#e879f9" stroke="#ffffff" strokeWidth={1.2} />
    </g>
  )
}
