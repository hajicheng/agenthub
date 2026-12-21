'use client'

import { Hand, MousePointer2 } from 'lucide-react'

import { cn } from '@/lib/utils'
import { useWorkflowStore } from '@/stores/workflow-store'

export function WorkflowToolbelt({ children }: { children: React.ReactNode }) {
  const tool = useWorkflowStore((s) => s.tool)
  const setTool = useWorkflowStore((s) => s.setTool)

  return (
    <div
      className="nodrag nopan pointer-events-auto absolute bottom-6 left-1/2 z-30 flex w-max max-w-full -translate-x-1/2 overflow-x-auto [&>*]:shrink-0 items-center gap-1 rounded-2xl border border-white/[0.08] bg-[#141418]/85 p-1.5 shadow-[0_8px_40px_rgba(0,0,0,0.6)] backdrop-blur-2xl"
      aria-label="画布工具栏"
    >
      {/* 选择 / 抓手工具 */}
      <ToolIconButton
        active={tool === 'move'}
        onClick={() => setTool('move')}
        title="选择工具 (V)"
      >
        <MousePointer2 className="size-4" />
      </ToolIconButton>
      <ToolIconButton
        active={tool === 'hand'}
        onClick={() => setTool('hand')}
        title="抓手平移 (H / 按住 Space)"
      >
        <Hand className="size-4" />
      </ToolIconButton>
      <div className="mx-1 h-5 w-px bg-white/10" />
      {children}
    </div>
  )
}

export function ToolIconButton({
  active,
  title,
  onClick,
  children,
}: {
  active?: boolean
  title: string
  onClick: () => void
  children: React.ReactNode
}) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      title={title}
      aria-label={title}
      className={cn(
        'inline-flex size-8 items-center justify-center rounded-xl transition',
        active
          ? 'bg-white/18 text-white shadow-inner'
          : 'text-white/75 hover:bg-white/10 hover:text-white',
      )}
    >
      {children}
    </button>
  )
}
