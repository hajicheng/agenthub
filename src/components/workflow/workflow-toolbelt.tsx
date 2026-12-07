'use client'

import { useReactFlow } from '@xyflow/react'
import {
  Bot,
  GitBranch,
  Hand,
  LayoutGrid,
  MousePointer2,
  Play,
  Repeat,
  ShieldCheck,
  Sparkles,
  Terminal,
  Workflow,
} from 'lucide-react'

import { cn } from '@/lib/utils'
import { useWorkflowStore, type WorkflowNodeKind } from '@/stores/workflow-store'

const ADD_BUTTONS: Array<{
  kind: WorkflowNodeKind
  label: string
  accent: string
  Icon: typeof Play
}> = [
  { kind: 'start', label: '开始', accent: 'hover:text-emerald-300', Icon: Play },
  { kind: 'agent', label: 'Agent', accent: 'hover:text-sky-300', Icon: Bot },
  { kind: 'condition', label: '条件', accent: 'hover:text-amber-300', Icon: GitBranch },
  { kind: 'human_gate', label: '人工', accent: 'hover:text-rose-300', Icon: ShieldCheck },
  { kind: 'script', label: '脚本', accent: 'hover:text-cyan-300', Icon: Terminal },
  { kind: 'loop', label: '循环', accent: 'hover:text-orange-300', Icon: Repeat },
  { kind: 'sub_workflow', label: '子流', accent: 'hover:text-violet-300', Icon: Workflow },
  { kind: 'output', label: '输出', accent: 'hover:text-fuchsia-300', Icon: Sparkles },
]

export function WorkflowToolbelt() {
  const { screenToFlowPosition, fitView } = useReactFlow()
  const tool = useWorkflowStore((s) => s.tool)
  const setTool = useWorkflowStore((s) => s.setTool)
  const addNode = useWorkflowStore((s) => s.addNode)
  const nodeCount = useWorkflowStore((s) => s.workflows[s.activeWorkflowId]?.nodes.length ?? 0)
  const autoLayoutActiveWorkflow = useWorkflowStore((s) => s.autoLayoutActiveWorkflow)

  const handleAddCenterNode = (kind: WorkflowNodeKind) => {
    const center = screenToFlowPosition({
      x: window.innerWidth * 0.55,
      y: window.innerHeight * 0.48,
    })
    const offset = ((nodeCount % 5) - 2) * 26
    addNode(kind, {
      x: Math.round((center.x - 130 + offset) / 26) * 26,
      y: Math.round((center.y - 60 + offset) / 26) * 26,
    })
  }

  return (
    <div
      className="nodrag nopan pointer-events-auto absolute bottom-6 left-1/2 z-30 flex -translate-x-1/2 items-center gap-1 rounded-2xl border border-white/[0.08] bg-[#141418]/85 p-1.5 shadow-[0_8px_40px_rgba(0,0,0,0.6)] backdrop-blur-2xl"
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

      {/* 快捷添加节点 */}
      {ADD_BUTTONS.map(({ kind, label, accent, Icon }) => (
        <button
          key={kind}
          type="button"
          onClick={() => handleAddCenterNode(kind)}
          title={`添加${label}节点`}
          className={cn(
            'inline-flex h-8 items-center gap-1.5 rounded-xl px-2.5 text-xs font-medium text-white/80 transition hover:bg-white/10',
            accent,
          )}
        >
          <Icon className="size-3.5" />
          <span>{label}</span>
        </button>
      ))}

      <div className="mx-1 h-5 w-px bg-white/10" />

      {/* 自动整理 */}
      <ToolIconButton
        onClick={() => {
          autoLayoutActiveWorkflow()
          window.requestAnimationFrame(() => {
            void fitView({ padding: 0.22, duration: 260 })
          })
        }}
        title="自动分层整理"
      >
        <LayoutGrid className="size-4" />
      </ToolIconButton>
    </div>
  )
}

function ToolIconButton({
  active = false,
  disabled = false,
  title,
  onClick,
  children,
}: {
  active?: boolean
  disabled?: boolean
  title: string
  onClick: () => void
  children: React.ReactNode
}) {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onClick}
      title={title}
      aria-label={title}
      className={cn(
        'inline-flex size-8 items-center justify-center rounded-xl transition',
        active
          ? 'bg-white/18 text-white shadow-inner'
          : 'text-white/75 hover:bg-white/10 hover:text-white',
        disabled && 'pointer-events-none opacity-35',
      )}
    >
      {children}
    </button>
  )
}
