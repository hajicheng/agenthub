'use client'

import { useReactFlow } from '@xyflow/react'
import { ChevronRight, GitBranch, LayoutGrid, Maximize2, Play, Repeat, Settings, ShieldCheck, Sparkles, Terminal, Workflow } from 'lucide-react'
import { useEffect, useState } from 'react'

import type { WorkflowExternalAgent } from '@/lib/ws/workflow-ws-service'
import { cn } from '@/lib/utils'
import { WORKFLOW_FIT_MAX_ZOOM } from '@/lib/workflow-viewport-cache'
import { useWorkflowStore, type WorkflowNodeKind } from '@/stores/workflow-store'

import { ProviderLogo } from './provider-logo'

export interface CanvasContextMenuState {
  clientX: number
  clientY: number
  localX: number
  localY: number
  height: number
}

const NODE_ITEMS: Array<{ kind: WorkflowNodeKind; label: string; Icon: typeof Play }> = [
  { kind: 'condition', label: '条件分支', Icon: GitBranch },
  { kind: 'human_gate', label: '人工审批', Icon: ShieldCheck },
  { kind: 'script', label: '本地脚本', Icon: Terminal },
  { kind: 'loop', label: '闭环循环', Icon: Repeat },
  { kind: 'sub_workflow', label: '子工作流', Icon: Workflow },
  { kind: 'start', label: '开始触发', Icon: Play },
  { kind: 'output', label: '输出汇总', Icon: Sparkles },
]

const rowClass = 'flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left hover:bg-white/10 hover:text-white disabled:opacity-50'

export function ExternalAgentChoices({ onPick, onConfigure, compact = false }: {
  onPick: (entry: WorkflowExternalAgent) => Promise<void>
  onConfigure: () => void
  compact?: boolean
}) {
  const runtime = useWorkflowStore((s) => s.runtime)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  if (!runtime) return <p role="status" className="px-2 py-1.5 text-xs text-white/55">正在读取本机 Agent…</p>
  const catalog = runtime.externalCatalog.filter((entry) => {
    const agent = runtime.availableAgents.find((item) => item.id === entry.agentId)
    const provider = runtime.providerSnapshots.find((item) => item.id === entry.providerInstanceId)
    return provider?.enabled !== false && !agent?.isBuiltin && !['custom', 'mock', 'claude-code'].includes(agent?.adapterName ?? '')
  })
  async function pick(entry: WorkflowExternalAgent) {
    setBusy(true)
    setError('')
    try { await onPick(entry) }
    catch (cause) { setError(cause instanceof Error ? cause.message : String(cause)) }
    finally { setBusy(false) }
  }

  if (!catalog.length) return <button type="button" className={rowClass} onClick={onConfigure}>
    <Settings className="size-3.5" />前往配置本机 Agent
  </button>

  return <div className={compact ? 'flex max-w-full flex-wrap justify-center gap-2' : 'grid'}>
    {(compact ? catalog.slice(0, 5) : catalog).map((entry) => {
      const status = entry.snapshot?.status
      const statusText = status === 'ready' ? '已就绪' : status === 'unauthenticated' ? '待认证'
        : status === 'not_installed' ? '未安装' : status ? '待检查' : '未探测'
      return <button key={entry.agentId ?? entry.providerInstanceId} type="button" disabled={busy}
        title={entry.name === entry.displayName ? statusText : `${entry.displayName} · ${statusText}`}
        className={compact ? 'inline-flex items-center gap-2 rounded-full border border-white/12 bg-[#19191e] px-3 py-1.5 text-xs text-white/80 hover:bg-white/12 disabled:opacity-45' : rowClass}
        onClick={() => void pick(entry)}>
        <ProviderLogo {...entry} size={16} />
        <span className="min-w-0 flex-1 truncate">{entry.name}</span>
        <span aria-label={statusText} className={cn('ml-1 size-1.5 shrink-0 rounded-full', status === 'ready'
          ? 'bg-emerald-400' : status === 'unauthenticated' ? 'bg-amber-400' : 'bg-white/35')} />
      </button>
    })}
    <button type="button" disabled={busy} onClick={onConfigure}
      className={compact
        ? 'inline-flex items-center gap-1.5 rounded-full border border-dashed border-white/18 bg-white/[0.03] px-3 py-1.5 text-xs text-white/65 hover:bg-white/10 hover:text-white disabled:opacity-45'
        : cn(rowClass, 'text-white/65')}>
      <Settings className="size-3.5" />配置本机 Agent…
    </button>
    {error && <p className="px-2 py-1 text-xs text-red-300" role="alert">{error}</p>}
  </div>
}

export function WorkflowContextMenu({ menu, onClose, onConfigure }: {
  menu: CanvasContextMenuState
  onClose: () => void
  onConfigure: () => void
}) {
  const { screenToFlowPosition, fitView } = useReactFlow()
  const addNode = useWorkflowStore((s) => s.addNode)
  const addExternalAgent = useWorkflowStore((s) => s.addExternalAgent)
  const autoLayout = useWorkflowStore((s) => s.autoLayoutActiveWorkflow)
  const snapEnabled = useWorkflowStore((s) => s.snapEnabled)
  const [more, setMore] = useState(false)

  useEffect(() => {
    function key(event: KeyboardEvent) {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('pointerdown', onClose)
    window.addEventListener('keydown', key)
    return () => {
      window.removeEventListener('pointerdown', onClose)
      window.removeEventListener('keydown', key)
    }
  }, [onClose])

  const point = () => screenToFlowPosition({ x: menu.clientX, y: menu.clientY }, { snapToGrid: snapEnabled })
  const upward = menu.localY > menu.height / 2
  return <div aria-label="画布右键菜单"
    style={{ left: menu.localX, ...(upward ? { bottom: menu.height - menu.localY } : { top: menu.localY }),
      maxHeight: (upward ? menu.localY : menu.height - menu.localY) - 6 }}
    onPointerDown={(event) => event.stopPropagation()} onContextMenu={(event) => event.preventDefault()}
    className="nodrag nopan nowheel absolute z-50 w-60 max-w-[calc(100%-12px)] overflow-auto rounded-xl border border-white/12 bg-[#18181d]/95 p-1.5 text-xs text-white/85 shadow-[0_12px_40px_rgba(0,0,0,0.65)] backdrop-blur-2xl">
    <div className="px-2.5 py-1 text-[11px] font-medium text-white/45">添加 Agent</div>
    <ExternalAgentChoices onPick={async (entry) => {
      await addExternalAgent(entry, point())
      onClose()
    }} onConfigure={() => { onClose(); onConfigure() }} />
    <div className="my-1 border-t border-white/10" />
    <button type="button" aria-expanded={more} className={rowClass}
      onPointerEnter={(event) => { if (event.pointerType === 'mouse') setMore(true) }} onClick={() => setMore(true)}
      onKeyDown={(event) => { if (event.key === 'ArrowLeft') setMore(false) }}>
      <ChevronRight className={cn('size-3.5 transition-transform', more && 'rotate-90')} />更多节点
    </button>
    {more && <div className="ml-3 border-l border-white/10 pl-1">
      {NODE_ITEMS.map(({ kind, label, Icon }) => <button type="button" key={kind} className={rowClass}
        onClick={() => { addNode(kind, point()); onClose() }}><Icon className="size-3.5" />{label}</button>)}
    </div>}
    <div className="my-1 border-t border-white/10" />
    <button type="button" className={rowClass} onClick={() => {
      autoLayout()
      onClose()
      window.requestAnimationFrame(() => { void fitView({ padding: 0.22, maxZoom: WORKFLOW_FIT_MAX_ZOOM, duration: 240 }) })
    }}><LayoutGrid className="size-3.5" />自动整理画布</button>
    <button type="button" className={rowClass} onClick={() => {
      void fitView({ padding: 0.22, maxZoom: WORKFLOW_FIT_MAX_ZOOM, duration: 240 })
      onClose()
    }}><Maximize2 className="size-3.5" />自适应视图</button>
  </div>
}
