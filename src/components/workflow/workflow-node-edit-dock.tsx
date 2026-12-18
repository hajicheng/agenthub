'use client'

import { useInternalNode, useReactFlow, useViewport } from '@xyflow/react'
import { ArrowUp, ChevronDown, RefreshCw, Square } from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'

import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { workflowApprovalModeSchema, type WorkflowNode } from '@/lib/workflow-model'
import { useWorkflowStore } from '@/stores/workflow-store'

import { useWorkflowAgentConfig } from './workflow-agent-config'

const approvalLabels = { ask: '询问', auto: '自动', full: '完全授权' } as const
const optionClass = 'flex w-full items-center rounded-md px-2 py-1.5 text-left text-xs hover:bg-white/10 focus-visible:outline-white'

function Pill({ label, children, accessibleName, onOpen }: {
  label: string; children: (close: () => void) => ReactNode; accessibleName: string; onOpen?: () => void
}) {
  const [open, setOpen] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)

  function handleEscape(event: KeyboardEvent<HTMLElement>) {
    if (!open || event.key !== 'Escape') return
    event.preventDefault()
    event.stopPropagation()
    setOpen(false)
    trigger.current?.focus()
  }

  return <Popover open={open} onOpenChange={(next) => {
    setOpen(next)
    if (next) onOpen?.()
  }}>
    <PopoverTrigger ref={trigger} onKeyDown={handleEscape} aria-label={accessibleName} title={label}
      className="inline-flex h-7 min-w-0 items-center gap-1 rounded-full border border-white/12 bg-white/[0.06] px-2.5 text-xs text-white/85 hover:bg-white/12">
      <span className="truncate">{label}</span><ChevronDown className="size-3 shrink-0 text-white/50" />
    </PopoverTrigger>
    <PopoverContent side="top" align="start" sideOffset={8}
      className="nodrag nopan nowheel max-h-72 w-60 overflow-auto border border-white/12 !bg-[#202026] !text-white"
      onPointerDown={(event) => event.stopPropagation()} onKeyDown={handleEscape}>
      {children(() => setOpen(false))}
    </PopoverContent>
  </Popover>
}

function ManualModelField({ modelId, onApply }: { modelId: string | null | undefined; onApply: (id: string | null) => void }) {
  const [draft, setDraft] = useState(modelId ?? '')
  return <form className="flex gap-1.5 border-t border-white/10 pt-2" onSubmit={(event) => {
    event.preventDefault()
    onApply(draft.trim() || null)
  }}>
    <input aria-label="手动输入模型 ID" placeholder="模型 ID" maxLength={200} value={draft}
      onChange={(event) => setDraft(event.target.value)}
      className="min-w-0 flex-1 rounded border border-white/15 bg-black/20 px-2 py-1 text-xs" />
    <button className="rounded px-2 text-xs hover:bg-white/10" type="submit">应用</button>
  </form>
}

export function WorkflowRuntimePills({ node }: { node: WorkflowNode }) {
  const { data } = node
  const { models, defaultModelId, modelId, effortLevels, effort, instanceId, snapshot, provider } = useWorkflowAgentConfig(data)
  const update = useWorkflowStore((s) => s.updateNodeData)
  const probe = useWorkflowStore((s) => s.probeProvider)
  const [probing, setProbing] = useState(false)
  const [error, setError] = useState('')

  const emptyModelsHint = models.length === 0 && instanceId
    ? snapshot?.status === 'unauthenticated'
      ? 'Provider 未认证：请先在本机 CLI 登录，或在「设置 → 本机 Agent」切换复用本机登录态后重试。'
      : snapshot?.status === 'not_installed'
        ? (snapshot.statusMessage || '未检测到该 Provider 可执行文件，请在「设置 → 本机 Agent」检查路径。')
        : snapshot?.status === 'incompatible' || snapshot?.status === 'error'
          ? (snapshot.statusMessage || '探测失败，请在「设置 → 本机 Agent」检查配置后重试。')
          : !snapshot
            ? '尚未探测模型，点击下方「探测模型」拉取列表。'
            : ''
    : ''

  async function refresh() {
    if (!instanceId) return
    setProbing(true)
    setError('')
    try { await probe(instanceId) }
    catch (cause) { setError(String(cause instanceof Error ? cause.message : cause)) }
    finally { setProbing(false) }
  }

  function chooseModel(value: string | null, close: () => void) {
    const next = models.find((model) => model.id === (value ?? defaultModelId))
    const previous = data.providerOptions?.reasoningEffort
    update(node.id, {
      modelId: value,
      ...(previous && next?.effortLevels && !next.effortLevels.includes(previous)
        ? { providerOptions: { ...data.providerOptions, reasoningEffort: null } } : {}),
    })
    close()
  }

  return <>
    <Pill label={modelId || '默认模型'} accessibleName="选择模型"
      onOpen={() => { if (provider?.driverKind === 'claude-code-cli' && !probing) void refresh() }}>
      {(close) => <>
        <button className={optionClass} type="button" onClick={() => chooseModel(null, close)}>
          默认（继承 Agent）
        </button>
        {models.map((model) => <button key={model.id} className={optionClass} title={model.id}
          aria-pressed={data.modelId === model.id} type="button" onClick={() => chooseModel(model.id, close)}>{model.name}</button>)}
        {emptyModelsHint && <p role="status" className="px-2 py-1.5 text-[11px] leading-relaxed text-amber-200/85">
          {emptyModelsHint}
        </p>}
        <ManualModelField key={JSON.stringify([data.agentId, data.modelId])}
          modelId={data.modelId} onApply={(value) => chooseModel(value, close)} />
        {instanceId && <button className={optionClass} type="button" disabled={probing} onClick={() => void refresh()}>
          <RefreshCw className={probing ? 'mr-2 size-3 animate-spin' : 'mr-2 size-3'} />{probing ? '探测中…' : '探测模型'}
        </button>}
        {error && <p role="alert" className="text-xs text-red-300">{error}</p>}
      </>}
    </Pill>
    {effortLevels.length > 0 && <Pill label={effort || '默认程度'} accessibleName="选择推理程度">
      {(close) => [null, ...effortLevels].map((level) => <button key={level ?? 'default'} className={optionClass} type="button"
        aria-pressed={(data.providerOptions?.reasoningEffort ?? null) === level} onClick={() => {
          update(node.id, { providerOptions: { ...data.providerOptions, reasoningEffort: level } })
          close()
        }}>{level ?? '默认（继承 Agent）'}</button>)}
    </Pill>}
    <Pill label={`审批 · ${data.approvalMode ? approvalLabels[data.approvalMode] : '继承'}`} accessibleName="选择审批模式">
      {(close) => [null, ...workflowApprovalModeSchema.options].map((mode) => <button key={mode ?? 'default'}
        className={optionClass} type="button" aria-pressed={(data.approvalMode ?? null) === mode} onClick={() => {
          update(node.id, { approvalMode: mode })
          close()
        }}>{mode ? approvalLabels[mode] : '继承会话'}</button>)}
    </Pill>
  </>
}

export function WorkflowNodeEditDock({ node, workflowId, hidden = false }: {
  node: WorkflowNode
  workflowId: string
  hidden?: boolean
}) {
  const [panel, setPanel] = useState<HTMLElement | null>(null)
  const { getViewport, setViewport } = useReactFlow()
  const { x, y, zoom } = useViewport()
  const anchor = useInternalNode<WorkflowNode>(node.id)
  const [draft, setDraft] = useState<string>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const pending = useRef<string | undefined>(undefined)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const positioned = useRef(false)
  const runtime = useWorkflowStore((s) => s.runtime)
  const connection = useWorkflowStore((s) => s.syncState)
  const run = runtime?.activeRun
  const attempt = runtime?.nodeRuns.find((item) => item.node_id === node.id)
  const running = !!run && ['queued', 'running', 'waiting_approval'].includes(run.status)
  const nodeRunning = running && !!attempt && ['queued', 'running', 'waiting_approval'].includes(attempt.status)

  const save = useCallback(() => {
    clearTimeout(timer.current)
    if (pending.current === undefined) return
    const prompt = pending.current
    pending.current = undefined
    useWorkflowStore.getState().updateNodeData(node.id, { prompt }, workflowId)
  }, [node.id, workflowId])

  useEffect(() => save, [save])

  useEffect(() => {
    const canvas = panel?.closest('.workflow-canvas-root')
    if (!panel || !canvas || hidden || positioned.current) return
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => {
        const bounds = canvas.getBoundingClientRect()
        const box = panel.getBoundingClientRect()
        positioned.current = true
        const dx = box.width <= bounds.width - 24
          ? Math.min(0, bounds.right - 12 - box.right) || Math.max(0, bounds.left + 12 - box.left) : 0
        const dy = box.height <= bounds.height - 132
          ? Math.min(0, bounds.bottom - 78 - box.bottom) || Math.max(0, bounds.top + 54 - box.top) : 0
        if (dx || dy) {
          const viewport = getViewport()
          void setViewport({ ...viewport, x: viewport.x + dx, y: viewport.y + dy })
        }
      })
    })
    return () => cancelAnimationFrame(frame)
  }, [getViewport, hidden, panel, setViewport])

  function change(value: string) {
    pending.current = value
    setDraft(value)
    clearTimeout(timer.current)
    timer.current = setTimeout(() => {
      save()
      setDraft(undefined)
    }, 300)
  }

  async function execute() {
    save()
    setDraft(undefined)
    setBusy(true)
    setError('')
    try {
      const { workflowCommand, runNode } = useWorkflowStore.getState()
      if (nodeRunning) {
        await workflowCommand('run.control', { runId: run.runId, nodeId: node.id, action: 'cancel' })
      } else {
        await runNode(node.id)
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }

  const width = anchor?.measured.width
  const height = anchor?.measured.height
  if (hidden || !anchor || !width || !height) return null
  const position = anchor.internals.positionAbsolute
  const prompt = draft ?? node.data.prompt ?? ''
  return <div className="nodrag nopan nowheel pointer-events-auto absolute z-35 -translate-x-1/2"
    style={{ left: x + (position.x + width / 2) * zoom, top: y + (position.y + height) * zoom + 14 }}
    onPointerDown={(event) => event.stopPropagation()}>
    <section ref={setPanel} aria-label="Agent 节点配置" className="w-[440px] max-w-[90vw] rounded-2xl border border-white/12 bg-[#16161a]/96 p-3 text-white shadow-[0_20px_56px_rgba(0,0,0,0.75)] backdrop-blur-2xl">
      <textarea aria-label="任务指令" placeholder="描述该 Agent 要执行的任务。输入 {{ 可引用上游节点输出。"
        rows={3} maxLength={100000} value={prompt} onChange={(event) => change(event.target.value)}
        onBlur={() => { save(); setDraft(undefined) }}
        className="w-full resize-y rounded-md bg-transparent p-1 text-sm outline-none placeholder:text-white/40 focus-visible:ring-1 focus-visible:ring-white/25" />
      <div className="pb-2 text-right text-[10px] tabular-nums text-white/40">{prompt.length}</div>
      <div className="flex items-center gap-1.5">
        <WorkflowRuntimePills node={node} />
        <button type="button" title={nodeRunning ? '停止节点' : '单步运行'} aria-label={nodeRunning ? '停止节点' : '单步运行'}
          disabled={busy || connection !== 'ready' || (running && !nodeRunning) || (!nodeRunning && !node.data.agentId)}
          onClick={() => void execute()}
          className="ml-auto grid size-8 shrink-0 place-items-center rounded-full bg-white text-black hover:bg-white/80 disabled:opacity-35">
          {nodeRunning ? <Square className="size-3.5 fill-current" /> : <ArrowUp className="size-4" />}
        </button>
      </div>
      {error && <p role="alert" className="mt-2 text-xs text-red-300">{error}</p>}
    </section>
  </div>
}
