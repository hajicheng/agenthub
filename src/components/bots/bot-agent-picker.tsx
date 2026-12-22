import { Check, ChevronDown, Cpu, RefreshCw, Search } from 'lucide-react'
import { useState } from 'react'

import { AgentAvatar } from '@/components/agent-avatar'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import type { AgentRow } from '@/db/schema'
import { fetchAgents } from '@/lib/api'
import { useAppStore } from '@/stores/app-store'
import { resolveAgentModelState } from '@/lib/composer-models'
import { cn } from '@/lib/utils'
import { ensureWorkflowAgent, probeWorkflowProvider, type fetchWorkflowProviders, type WorkflowProviderProbe } from '@/lib/ws/workflow-ws-service'

export type Directory = Awaited<ReturnType<typeof fetchWorkflowProviders>>
export type BotTarget = Pick<AgentRow, 'id' | 'name' | 'adapterName' | 'modelId' | 'modelProvider' | 'providerOptions' | 'providerInstanceId'> & {
  needsAgent?: boolean
  snapshot?: WorkflowProviderProbe | null
}

export function botTargets(agents: AgentRow[], directory?: { instances: Pick<Directory['instances'][number], 'id' | 'lastSnapshot'>[]; externalCatalog: Directory['externalCatalog'] }): BotTarget[] {
  const targets: BotTarget[] = agents.map((agent) => {
    const entry = directory?.externalCatalog.find((item) => item.agentId === agent.id)
    const instance = directory?.instances.find((item) => item.id === agent.providerInstanceId)
    return { ...agent, snapshot: instance?.lastSnapshot ?? entry?.snapshot }
  })
  for (const entry of directory?.externalCatalog ?? []) {
    if (entry.agentId || !entry.providerInstanceId || agents.some((a) => a.providerInstanceId === entry.providerInstanceId)) continue
    targets.push({ id: 'instance-' + entry.providerInstanceId, name: entry.displayName,
      adapterName: 'external', providerInstanceId: entry.providerInstanceId, modelProvider: null,
      providerOptions: entry.providerOptions, modelId: entry.modelId ?? null, snapshot: entry.snapshot, needsAgent: true })
  }
  return targets
}

export async function resolveBotAgentId(target: BotTarget): Promise<string> {
  if (!target.needsAgent) return target.id
  if (!target.providerInstanceId) throw new Error('请重新选择智能体')
  const agent = await ensureWorkflowAgent(target.providerInstanceId)
  useAppStore.getState().setAgents(await fetchAgents())
  return agent.id
}

export type BotChoice = { id: string; modelId?: string; reasoningEffort?: string }

const effortNames: Record<string, string> = {
  none: '关', off: '关', minimal: '最低', low: '低', medium: '中', high: '高', xhigh: '极高', max: '最大', ultra: '超高',
}

export function BotAgentPicker({ targets, selected, choice, onChange }: {
  targets: BotTarget[]; selected?: BotTarget; choice?: BotChoice; onChange: (next: BotChoice) => void
}) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [snapshots, setSnapshots] = useState<Record<string, WorkflowProviderProbe>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const needle = query.trim().toLowerCase()
  const rows = targets.map((agent) => {
    const snapshot = snapshots[agent.id] ?? agent.snapshot
    const resolved = resolveAgentModelState({ agent, snapshot, override: choice?.id === agent.id ? choice : null })
    const match = agent.name.toLowerCase().includes(needle)
    const models = resolved.models.filter((m) => match || (m.id + ' ' + m.name).toLowerCase().includes(needle))
    return { agent, resolved, models, match }
  })
  const visible = rows.filter((row) => row.match || row.models.length)
  const active = rows.find((row) => row.agent.id === selected?.id)
  const preview = visible.find((row) => row === active) ?? visible[0]
  const modelName = active?.resolved.models.find((m) => m.id === active.resolved.effectiveModelId)?.name
  const effort = active?.resolved.effectiveEffort

  async function refresh(agent: BotTarget) {
    if (!agent.providerInstanceId) return
    setBusy(true)
    setError('')
    try {
      const snapshot = await probeWorkflowProvider(agent.providerInstanceId)
      setSnapshots((prev) => ({ ...prev, [agent.id]: snapshot }))
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally { setBusy(false) }
  }

  return <Popover open={open} onOpenChange={(next) => { setOpen(next); setQuery(''); setError('') }}>
    <PopoverTrigger aria-label="选择智能体与模型" className="flex h-10 w-full min-w-0 items-center gap-2 rounded-lg border bg-background px-2.5 text-sm shadow-xs hover:bg-muted/50">
      {selected ? <AgentAvatar agent={selected} size="xs" /> : <Cpu className="size-4" />}
      <span className="min-w-0 flex-1 truncate text-left">{selected?.name ?? '选择智能体'}</span>
      <ChevronDown className="size-4 shrink-0 text-muted-foreground" />
    </PopoverTrigger>
    {modelName && <div className="mt-1 truncate text-xs text-muted-foreground" title={modelName}>
      {modelName}{effort && ` · 推理 ${effortNames[effort] ?? effort}`}
    </div>}
    <PopoverContent align="end" className="w-[min(33rem,calc(100vw-2rem))] gap-2 rounded-xl p-2 shadow-xl">
      <label className="flex h-9 items-center gap-2 rounded-lg bg-muted/70 px-2.5">
        <Search className="size-4 text-muted-foreground" />
        <input aria-label="搜索智能体和模型" placeholder="搜索所有智能体和模型…" value={query}
          onChange={(e) => setQuery(e.target.value)} className="min-w-0 flex-1 bg-transparent outline-none" />
      </label>
      {!preview ? <p className="p-4 text-center text-muted-foreground">没有匹配的智能体或模型</p> :
        <div className="grid grid-cols-[minmax(0,2fr)_minmax(0,3fr)] gap-1 text-[13px]">
          <div className="max-h-[min(32vh,16rem)] overflow-auto pr-1">
            {visible.map(({ agent }) => <button key={agent.id} type="button" aria-pressed={selected?.id === agent.id}
              onClick={() => { onChange({ id: agent.id }); setQuery(''); setError('') }}
              className={cn('flex w-full items-center gap-2 rounded-lg p-2 text-left hover:bg-muted', agent.id === preview.agent.id && 'bg-muted')}>
              <AgentAvatar agent={agent} size="xs" /><span className="truncate">{agent.name}</span>
              {agent.id === selected?.id && <Check className="ml-auto size-3.5 shrink-0" />}
            </button>)}
          </div>
          <div className="max-h-[min(32vh,16rem)] overflow-auto rounded-lg bg-muted/45 p-1">
            <div className="flex items-center justify-between px-2 py-1 text-xs text-muted-foreground">
              模型
              {preview.agent.providerInstanceId && <button type="button" title="刷新模型列表" disabled={busy}
                onClick={() => void refresh(preview.agent)}><RefreshCw className={cn('size-3.5', busy && 'animate-spin')} /></button>}
            </div>
            <button type="button" onClick={() => onChange({ id: preview.agent.id })}
              className="flex w-full items-center justify-between rounded-md px-2 py-1.5 hover:bg-muted">
              跟随智能体默认{preview === active && !choice?.modelId && <Check className="size-3.5" />}
            </button>
            {preview.models.map((model) => <button type="button" key={model.id} title={model.id}
              onClick={() => onChange({ id: preview.agent.id, modelId: model.id })}
              className={cn('flex w-full items-center justify-between rounded-md px-2 py-1.5 text-left hover:bg-muted',
                preview === active && choice?.modelId === model.id && 'bg-background shadow-xs')}>
              <span className="truncate">{model.name}</span>
              {preview === active && choice?.modelId === model.id && <Check className="size-3.5 shrink-0" />}
            </button>)}
          </div>
        </div>}
      {preview && preview === active && preview.resolved.effortLevels.length > 0 &&
        <div className="flex flex-wrap items-center gap-1 border-t px-1 pt-2 text-xs">
          <span className="mr-2 text-muted-foreground">推理强度</span>
          {['', ...preview.resolved.effortLevels].map((level) => <button type="button" key={level}
            aria-pressed={(choice?.reasoningEffort ?? '') === level}
            onClick={() => onChange({ id: preview.agent.id, modelId: choice?.modelId, reasoningEffort: level || undefined })}
            className="rounded-md px-2 py-1.5 hover:bg-muted aria-pressed:bg-primary aria-pressed:text-primary-foreground">
            {level ? effortNames[level] ?? level : '默认'}
          </button>)}
        </div>}
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
      <div className="flex items-center justify-end border-t pt-1">
        <button type="button" onClick={() => setOpen(false)} className="rounded-md px-3 py-1 text-xs font-medium hover:bg-muted">完成</button>
      </div>
    </PopoverContent>
  </Popover>
}
