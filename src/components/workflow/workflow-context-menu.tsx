'use client'

import { useReactFlow } from '@xyflow/react'
import { Bot, GitBranch, LayoutGrid, Maximize2, Play, Repeat, ShieldCheck, Sparkles, Terminal, Workflow } from 'lucide-react'
import { useEffect } from 'react'

import { useWorkflowStore, type WorkflowNodeKind } from '@/stores/workflow-store'

export interface CanvasContextMenuState {
  clientX: number
  clientY: number
  localX: number
  localY: number
}

const NODE_ITEMS: Array<{ kind: WorkflowNodeKind; label: string; Icon: typeof Play }> = [
  { kind: 'start', label: '添加「开始」节点', Icon: Play },
  { kind: 'agent', label: '添加「Agent」节点', Icon: Bot },
  { kind: 'condition', label: '添加「条件分支」节点', Icon: GitBranch },
  { kind: 'human_gate', label: '添加「人工关卡」节点', Icon: ShieldCheck },
  { kind: 'script', label: '添加「本地脚本」节点', Icon: Terminal },
  { kind: 'loop', label: '添加「闭环循环」节点', Icon: Repeat },
  { kind: 'sub_workflow', label: '添加「子工作流」节点', Icon: Workflow },
  { kind: 'output', label: '添加「输出汇总」节点', Icon: Sparkles },
]

export function WorkflowContextMenu({
  menu,
  onClose,
}: {
  menu: CanvasContextMenuState | null
  onClose: () => void
}) {
  const { screenToFlowPosition, fitView } = useReactFlow()
  const addNode = useWorkflowStore((s) => s.addNode)
  const autoLayoutActiveWorkflow = useWorkflowStore((s) => s.autoLayoutActiveWorkflow)

  useEffect(() => {
    if (!menu) return
    const handleDismiss = () => onClose()
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('pointerdown', handleDismiss)
    window.addEventListener('keydown', handleKey)
    return () => {
      window.removeEventListener('pointerdown', handleDismiss)
      window.removeEventListener('keydown', handleKey)
    }
  }, [menu, onClose])

  if (!menu) return null

  const handleAdd = (kind: WorkflowNodeKind) => {
    const flowPos = screenToFlowPosition({ x: menu.clientX, y: menu.clientY })
    addNode(kind, {
      x: Math.round(flowPos.x / 26) * 26,
      y: Math.round(flowPos.y / 26) * 26,
    })
    onClose()
  }

  return (
    <div
      style={{ left: menu.localX, top: menu.localY }}
      onPointerDown={(e) => e.stopPropagation()}
      className="nodrag nopan absolute z-50 w-48 rounded-2xl border border-white/10 bg-[#18181d]/95 p-1.5 text-xs text-white/85 shadow-[0_12px_40px_rgba(0,0,0,0.65)] backdrop-blur-2xl"
    >
      <div className="px-2 py-1 text-[10px] font-medium uppercase tracking-wider text-white/40">
        在此处创建节点
      </div>
      {NODE_ITEMS.map(({ kind, label, Icon }) => (
        <button
          key={kind}
          type="button"
          onClick={() => handleAdd(kind)}
          className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left transition hover:bg-white/10 hover:text-white"
        >
          <Icon className="size-3.5 text-white/65" />
          <span>{label}</span>
        </button>
      ))}
      <div className="my-1 h-px bg-white/10" />
      <button
        type="button"
        onClick={() => {
          autoLayoutActiveWorkflow()
          onClose()
          window.requestAnimationFrame(() => {
            void fitView({ padding: 0.22, duration: 240 })
          })
        }}
        className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left transition hover:bg-white/10 hover:text-white"
      >
        <LayoutGrid className="size-3.5 text-white/65" />
        <span>自动整理画布</span>
      </button>
      <button
        type="button"
        onClick={() => {
          void fitView({ padding: 0.22, duration: 240 })
          onClose()
        }}
        className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left transition hover:bg-white/10 hover:text-white"
      >
        <Maximize2 className="size-3.5 text-white/65" />
        <span>自适应视图</span>
      </button>
    </div>
  )
}
