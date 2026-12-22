'use client'

import {
  Check,
  Cpu,
  RefreshCw,
  RotateCcw,
  Search,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { botTargets, resolveBotAgentId } from '@/components/bots/bot-agent-picker'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { ProviderLogo, supportsProviderLogo } from '@/components/workflow/provider-logo'
import type {
  AgentRow,
  ConversationRuntimeOverrides,
  ConversationWithMeta,
  RuntimeModelOverride,
} from '@/db/schema'
import { switchBotChatAgent, updateConversationRuntimeOverrides } from '@/lib/api'
import {
  clearAgentRuntimeOverride,
  clearAllWorkflowRuntimeOverrides,
  clearWorkflowNodeRuntimeOverride,
  formatEffortLabel,
  isExternalAdapter,
  resolveAgentModelState,
  setAgentRuntimeOverride,
  setWorkflowNodeRuntimeOverride,
  type ResolvedModelState,
} from '@/lib/composer-models'
import { cn } from '@/lib/utils'
import type { WorkflowDocument, WorkflowNode } from '@/lib/workflow-model'
import {
  fetchWorkflowProviders,
  listWorkflows,
  probeWorkflowProvider,
  type WorkflowExternalAgent,
  type WorkflowProviderProbe,
} from '@/lib/ws/workflow-ws-service'
import { useAppStore } from '@/stores/app-store'
import { useWorkflowStore } from '@/stores/workflow-store'

interface ProviderDirectory {
  instances: Array<{
    id: string
    driverKind: string
    displayName: string
    accentColor?: string | null
    config?: { acpAgentId?: string | null }
    lastSnapshot: WorkflowProviderProbe | null
  }>
  externalCatalog: WorkflowExternalAgent[]
}

export interface ComposerModelControlsProps {
  conversation: ConversationWithMeta
  workflowMode: boolean
  boundWorkflowId: string | null
  mentionedAgent?: AgentRow
  disabled?: boolean
  onError?: (message: string | null) => void
}

interface TargetEntry {
  key: string
  title: string
  subtitle?: string
  agent: AgentRow
  instanceId: string | null
  snapshot: WorkflowProviderProbe | null
  resolved: ResolvedModelState
  onSelectModel: (modelId: string | null) => void
  onSelectEffort: (effort: string | null) => void
  onReset: () => void
}

const OFF_LEVELS = new Set(['off', 'none'])
const NAMED_LEVELS = new Set(['max', 'ultra', 'ultracode', 'default'])

/** Pixel-sharp rising effort bars matching t3code's EffortGlyph. */
function EffortGlyph({
  count,
  filled,
  height = 14,
}: {
  count: number
  filled: number
  height?: number
}) {
  const safeCount = Math.max(2, Math.min(7, count))
  const step = 4
  const width = step * safeCount - 2
  const maxBar = height - 2
  const barStep = Math.max(1, Math.round(maxBar / 2 / Math.max(safeCount - 1, 1)))
  const heights = Array.from(
    { length: safeCount },
    (_, i) => maxBar - (safeCount - 1 - i) * barStep,
  )

  return (
    <svg
      aria-hidden="true"
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      style={{ width, height }}
      className="shrink-0 text-current"
    >
      {heights.map((barHeight, i) => (
        <rect
          key={i}
          x={i * step}
          y={maxBar - barHeight}
          width={2}
          height={barHeight}
          rx={0.5}
          fill="currentColor"
          opacity={i < filled ? 1 : 0.35}
        />
      ))}
    </svg>
  )
}

function resolveEffortVisual(levels: readonly string[], current: string | null) {
  if (!current || levels.length === 0) return null
  const lower = current.toLowerCase()
  const ordinary = levels.filter((lvl) => !NAMED_LEVELS.has(lvl.toLowerCase()))
  if (NAMED_LEVELS.has(lower)) {
    return {
      count: Math.max(3, Math.min(5, ordinary.length || 4)),
      filled: Math.max(3, Math.min(5, ordinary.length || 4)),
      word: formatEffortLabel(current),
    }
  }
  if (ordinary.length < 2 || ordinary.length > 7) {
    return { count: 0, filled: 0, word: formatEffortLabel(current) }
  }
  const normalized = OFF_LEVELS.has(ordinary[ordinary.length - 1].toLowerCase())
    ? [...ordinary].reverse()
    : ordinary
  const startsAtOff = OFF_LEVELS.has(normalized[0].toLowerCase())
  const count = startsAtOff ? normalized.length - 1 : normalized.length
  const idx = normalized.findIndex((lvl) => lvl.toLowerCase() === lower)
  if (idx < 0) return { count: 0, filled: 0, word: formatEffortLabel(current) }
  return {
    count,
    filled: startsAtOff ? idx : idx + 1,
    word: null,
  }
}

function TargetIcon({
  driverKind,
  acpAgentId,
  size = 16,
}: {
  driverKind?: string
  acpAgentId?: string | null
  size?: number
}) {
  if (driverKind && supportsProviderLogo(driverKind)) {
    return (
      <ProviderLogo
        driverKind={driverKind}
        acpAgentId={acpAgentId}
        size={size}
        forceDark={false}
      />
    )
  }
  return <Cpu className="shrink-0 text-muted-foreground" style={{ width: size, height: size }} />
}

/** 对齐 t3code ProviderModelPicker + ModelPickerSidebar + ComposerEffortColumn 的统一模型与思考强度选择器 */
export function ComposerModelControls({
  conversation,
  workflowMode,
  boundWorkflowId,
  mentionedAgent,
  disabled,
  onError,
}: ComposerModelControlsProps) {
  const agents = useAppStore((s) => s.agents)
  const botRecord = useAppStore((s) => (conversation.botId ? s.bots[conversation.botId] : null))
  const upsertConversation = useAppStore((s) => s.upsertConversation)
  const storeWorkflows = useWorkflowStore((s) => s.workflows)
  const workflowHydrated = useWorkflowStore((s) => s.hydrated)

  const [directory, setDirectory] = useState<ProviderDirectory | null>(null)
  const [fetchedWorkflows, setFetchedWorkflows] = useState<Record<string, WorkflowDocument>>({})
  const [open, setOpen] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [selectedTargetKey, setSelectedTargetKey] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [probingId, setProbingId] = useState<string | null>(null)
  const searchRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    let active = true
    fetchWorkflowProviders()
      .then((res) => {
        if (!active) return
        setDirectory({
          instances: res.instances.map((i) => ({
            id: i.id,
            driverKind: i.driverKind,
            displayName: i.displayName,
            accentColor: i.accentColor,
            config: {
              acpAgentId:
                typeof i.config?.acpAgentId === 'string' ? i.config.acpAgentId : null,
            },
            lastSnapshot: i.lastSnapshot,
          })),
          externalCatalog: res.externalCatalog,
        })
      })
      .catch(() => {
        // Non-loopback or offline: built-in presets still work seamlessly.
      })
    return () => {
      active = false
    }
  }, [])

  const storeBoundWorkflow = useMemo(
    () => (boundWorkflowId && workflowHydrated ? storeWorkflows[boundWorkflowId] ?? null : null),
    [boundWorkflowId, storeWorkflows, workflowHydrated],
  )

  useEffect(() => {
    if (!boundWorkflowId || storeBoundWorkflow) return
    let active = true
    listWorkflows()
      .then((list) => {
        if (!active) return
        setFetchedWorkflows(Object.fromEntries(list.map((w) => [w.id, w])))
      })
      .catch(() => {
        // Ignore transient fetch errors; picker will stay hidden until workflow loads.
      })
    return () => {
      active = false
    }
  }, [boundWorkflowId, storeBoundWorkflow])

  const activeWorkflowDoc =
    storeBoundWorkflow ?? (boundWorkflowId ? fetchedWorkflows[boundWorkflowId] ?? null : null)

  const lookupProvider = useCallback(
    (agent: AgentRow, fallbackInstanceId?: string | null) => {
      const catalog = directory?.externalCatalog.find((c) => c.agentId === agent.id)
      const instanceId =
        agent.providerInstanceId ?? catalog?.providerInstanceId ?? fallbackInstanceId ?? null
      const instance = instanceId
        ? directory?.instances.find((i) => i.id === instanceId)
        : undefined
      return {
        instanceId,
        snapshot: instance?.lastSnapshot ?? catalog?.snapshot ?? null,
        driverKind: instance?.driverKind ?? catalog?.driverKind,
        acpAgentId: instance?.config?.acpAgentId ?? catalog?.acpAgentId ?? null,
      }
    },
    [directory],
  )

  const canSwitchAgent = botRecord?.sourceKind === 'agent' && conversation.mode === 'single' &&
    !mentionedAgent && !boundWorkflowId && botRecord.state === 'active'
  const chatAgents = useMemo(
    () => canSwitchAgent ? botTargets(Object.values(agents), directory ?? undefined) : [],
    [agents, canSwitchAgent, directory],
  )

  async function changeChatAgent(id: string) {
    const target = chatAgents.find((item) => item.id === id)
    if (!target || busy || disabled || id === conversation.agentIds[0]) return
    setBusy(true)
    onError?.(null)
    try {
      const agentId = await resolveBotAgentId(target)
      upsertConversation(await switchBotChatAgent(conversation.id, agentId))
      setSearchQuery('')
    } catch (err) {
      onError?.(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const persistOverrides = useCallback(
    async (next: ConversationRuntimeOverrides) => {
      setBusy(true)
      onError?.(null)
      try {
        const updated = await updateConversationRuntimeOverrides(conversation.id, next)
        upsertConversation(updated)
      } catch (err) {
        onError?.(err instanceof Error ? err.message : String(err))
      } finally {
        setBusy(false)
      }
    },
    [conversation.id, onError, upsertConversation],
  )

  const probeInstance = useCallback(
    async (instanceId: string) => {
      setProbingId(instanceId)
      onError?.(null)
      try {
        const snapshot = await probeWorkflowProvider(instanceId)
        setDirectory((prev) => {
          if (!prev) return prev
          return {
            ...prev,
            instances: prev.instances.map((item) =>
              item.id === instanceId ? { ...item, lastSnapshot: snapshot } : item,
            ),
            externalCatalog: prev.externalCatalog.map((item) =>
              item.providerInstanceId === instanceId ? { ...item, snapshot } : item,
            ),
          }
        })
      } catch (err) {
        onError?.(err instanceof Error ? err.message : String(err))
      } finally {
        setProbingId(null)
      }
    },
    [onError],
  )

  const inWorkflowDispatch = Boolean(boundWorkflowId && workflowMode && !mentionedAgent)

  const workflowAgentNodes: WorkflowNode[] = useMemo(() => {
    if (!inWorkflowDispatch || !activeWorkflowDoc) return []
    return activeWorkflowDoc.nodes.filter((n) => n.data.kind === 'agent' && Boolean(n.data.agentId))
  }, [activeWorkflowDoc, inWorkflowDispatch])

  const targets: TargetEntry[] = useMemo(() => {
    if (!inWorkflowDispatch) {
      const targetAgent = mentionedAgent
        ? mentionedAgent
        : conversation.mode === 'single'
          ? agents[conversation.agentIds[0]]
          : agents[
              conversation.agentIds.find((id) => agents[id]?.isOrchestrator) ??
                conversation.agentIds[0]
            ]
      if (!targetAgent) return []
      const prov = lookupProvider(targetAgent)
      const override = conversation.runtimeOverrides?.agents?.[targetAgent.id]
      const resolved = resolveAgentModelState({
        agent: targetAgent,
        snapshot: prov.snapshot,
        driverKind: prov.driverKind,
        acpAgentId: prov.acpAgentId,
        baseModelId: !mentionedAgent && botRecord?.agentId === targetAgent.id ? botRecord?.modelId ?? null : null,
        baseEffort: !mentionedAgent && botRecord?.agentId === targetAgent.id ? botRecord?.reasoningEffort ?? null : null,
        override,
      })
      const apply = (patch: RuntimeModelOverride) => {
        void persistOverrides(
          setAgentRuntimeOverride(conversation.runtimeOverrides, targetAgent.id, patch),
        )
      }
      return [
        {
          key: targetAgent.id,
          title: targetAgent.name,
          agent: targetAgent,
          instanceId: prov.instanceId,
          snapshot: prov.snapshot,
          resolved,
          onSelectModel: (modelId) => {
            const nextModel = resolved.models.find(
              (m) => m.id === (modelId ?? resolved.defaultModelId),
            )
            const keepEffort =
              resolved.overriddenEffort &&
              nextModel?.effortLevels?.includes(resolved.overriddenEffort)
                ? resolved.overriddenEffort
                : null
            apply({ modelId, reasoningEffort: keepEffort })
          },
          onSelectEffort: (reasoningEffort) => apply({ reasoningEffort }),
          onReset: () =>
            void persistOverrides(
              clearAgentRuntimeOverride(conversation.runtimeOverrides, targetAgent.id),
            ),
        },
      ]
    }

    if (!boundWorkflowId) return []
    const wfOverrides = conversation.runtimeOverrides?.workflowNodes?.[boundWorkflowId] ?? {}
    return workflowAgentNodes.flatMap((node): TargetEntry[] => {
      const agent = node.data.agentId ? agents[node.data.agentId] : undefined
      if (!agent) return []
      const prov = lookupProvider(agent, node.data.providerInstanceId)
      const resolved = resolveAgentModelState({
        agent,
        snapshot: prov.snapshot,
        driverKind: prov.driverKind,
        acpAgentId: prov.acpAgentId,
        baseModelId: node.data.modelId,
        baseEffort: node.data.providerOptions?.reasoningEffort,
        override: wfOverrides[node.id],
      })
      const apply = (patch: RuntimeModelOverride) => {
        void persistOverrides(
          setWorkflowNodeRuntimeOverride(
            conversation.runtimeOverrides,
            boundWorkflowId,
            node.id,
            patch,
          ),
        )
      }
      return [
        {
          key: node.id,
          title: node.data.title || agent.name,
          subtitle: node.data.title && node.data.title !== agent.name ? agent.name : undefined,
          agent,
          instanceId: prov.instanceId,
          snapshot: prov.snapshot,
          resolved,
          onSelectModel: (modelId) => {
            const nextModel = resolved.models.find(
              (m) => m.id === (modelId ?? resolved.defaultModelId),
            )
            const keepEffort =
              resolved.overriddenEffort &&
              nextModel?.effortLevels?.includes(resolved.overriddenEffort)
                ? resolved.overriddenEffort
                : null
            apply({ modelId, reasoningEffort: keepEffort })
          },
          onSelectEffort: (reasoningEffort) => apply({ reasoningEffort }),
          onReset: () =>
            void persistOverrides(
              clearWorkflowNodeRuntimeOverride(
                conversation.runtimeOverrides,
                boundWorkflowId,
                node.id,
              ),
            ),
        },
      ]
    })
  }, [
    agents,
    botRecord?.agentId,
    botRecord?.modelId,
    botRecord?.reasoningEffort,
    boundWorkflowId,
    conversation.agentIds,
    conversation.mode,
    conversation.runtimeOverrides,
    inWorkflowDispatch,
    lookupProvider,
    mentionedAgent,
    persistOverrides,
    workflowAgentNodes,
  ])

  const activeTarget = useMemo(() => {
    if (targets.length === 0) return null
    return targets.find((t) => t.key === selectedTargetKey) ?? targets[0]
  }, [selectedTargetKey, targets])

  const filteredModels = useMemo(() => {
    if (!activeTarget) return []
    const q = searchQuery.trim().toLowerCase()
    if (!q) return activeTarget.resolved.models
    return activeTarget.resolved.models.filter(
      (m) => m.name.toLowerCase().includes(q) || m.id.toLowerCase().includes(q),
    )
  }, [activeTarget, searchQuery])

  useEffect(() => {
    if (!open) return
    const timer = window.setTimeout(() => searchRef.current?.focus(), 20)
    return () => window.clearTimeout(timer)
  }, [open, activeTarget?.key])

  if (!activeTarget) return null

  const isMultiNode = targets.length > 1
  const overriddenCount = targets.filter((t) => t.resolved.isOverridden).length
  const singleResolved = targets[0].resolved
  const singleModelObj = singleResolved.models.find((m) => m.id === singleResolved.effectiveModelId)
  const singleModelLabel = singleModelObj?.name || singleResolved.effectiveModelId || '默认模型'
  const singleEffortVisual = resolveEffortVisual(
    singleResolved.effortLevels,
    singleResolved.effectiveEffort,
  )

  const activeResolved = activeTarget.resolved
  const activeModelObj = activeResolved.models.find((m) => m.id === activeResolved.effectiveModelId)
  const activeModelLabel = activeModelObj?.name || activeResolved.effectiveModelId || '默认模型'
  const activeExternal = isExternalAdapter(activeTarget.agent)
  const activeProbing = Boolean(activeTarget.instanceId && probingId === activeTarget.instanceId)

  const trimmedQuery = searchQuery.trim()
  const exactMatch = activeResolved.models.some(
    (m) => m.id.toLowerCase() === trimmedQuery.toLowerCase(),
  )

  const emptyModelsNotice =
    activeExternal && activeResolved.models.length === 0 && activeTarget.instanceId
      ? activeTarget.snapshot?.status === 'unauthenticated'
        ? '未认证：请先在本机 CLI 完成登录。'
        : activeTarget.snapshot?.status === 'not_installed'
          ? activeTarget.snapshot.statusMessage || '未检测到该 Provider 可执行文件。'
          : !activeTarget.snapshot
            ? '尚未探测模型列表，点击右下角「刷新模型」拉取。'
            : '当前 Provider 未返回可用模型。'
      : null

  const multiTriggerLabel = (() => {
    const names = targets
      .slice(0, 2)
      .map((t) => {
        const m = t.resolved.models.find((item) => item.id === t.resolved.effectiveModelId)
        return m?.name || t.resolved.effectiveModelId || t.title
      })
    return targets.length > 2 ? `${names.join(', ')} +${targets.length - 2}` : names.join(', ')
  })()

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next)
        if (!next) {
          setSearchQuery('')
        } else if (
          activeResolved.driverKind === 'claude-code-cli' &&
          activeResolved.models.length === 0 &&
          activeTarget.instanceId &&
          !activeProbing
        ) {
          void probeInstance(activeTarget.instanceId)
        }
      }}
    >
      <PopoverTrigger
        disabled={disabled || busy}
        aria-label={isMultiNode ? `编排模型：${multiTriggerLabel}` : `模型：${singleModelLabel}`}
        title={
          isMultiNode
            ? `${multiTriggerLabel}（仅作用于当前对话，不修改原编排）`
            : `${targets[0].title} · ${singleModelLabel}${singleResolved.effectiveEffort ? ` · ${formatEffortLabel(singleResolved.effectiveEffort)}` : ''}`
        }
        className={cn(
          'group/model-trigger inline-flex h-7 max-w-[42vw] cursor-pointer items-center gap-1.5 rounded-full px-2 text-xs font-medium transition outline-none select-none sm:max-w-60',
          'text-foreground/80 hover:bg-accent hover:text-foreground data-popup-open:bg-accent data-popup-open:text-foreground',
          'focus-visible:ring-2 focus-visible:ring-ring',
          (disabled || busy) && 'pointer-events-none opacity-50',
        )}
      >
        {isMultiNode ? (
          <>
            {/* t3code 多模型叠放图标组 */}
            <span className="flex shrink-0 items-center -space-x-1" aria-hidden="true">
              {targets.slice(0, 3).map((t) => (
                <span
                  key={t.key}
                  className="inline-flex size-4 items-center justify-center rounded-full bg-background ring-2 ring-background"
                >
                  <TargetIcon
                    driverKind={t.resolved.driverKind}
                    acpAgentId={t.resolved.acpAgentId}
                    size={14}
                  />
                </span>
              ))}
              {targets.length > 3 && (
                <span className="relative z-10 inline-flex size-4 items-center justify-center rounded-full bg-muted text-[9px] text-muted-foreground ring-2 ring-background">
                  +{targets.length - 3}
                </span>
              )}
            </span>
            <span className="min-w-0 truncate">{multiTriggerLabel}</span>
            {overriddenCount > 0 && (
              <span
                aria-label={`已覆写 ${overriddenCount} 个节点`}
                className="size-1.5 shrink-0 rounded-full bg-primary"
              />
            )}
          </>
        ) : (
          <>
            <TargetIcon
              driverKind={singleResolved.driverKind}
              acpAgentId={singleResolved.acpAgentId}
              size={15}
            />
            <span className="min-w-0 truncate">{canSwitchAgent && `${activeTarget.title} · `}{singleModelLabel}</span>
            {singleEffortVisual && (
              <span className="flex shrink-0 items-center gap-1 text-muted-foreground group-hover/model-trigger:text-foreground group-data-popup-open/model-trigger:text-foreground">
                {singleEffortVisual.word ? (
                  <span className="text-[11px] font-normal">{singleEffortVisual.word}</span>
                ) : singleEffortVisual.count > 0 ? (
                  <EffortGlyph
                    count={singleEffortVisual.count}
                    filled={singleEffortVisual.filled}
                    height={13}
                  />
                ) : null}
              </span>
            )}
            {singleResolved.isOverridden && (
              <span
                aria-label="当前对话已覆写"
                className="size-1.5 shrink-0 rounded-full bg-primary"
              />
            )}
          </>
        )}
      </PopoverTrigger>

      {/* t3code 风格紧凑多栏停靠弹窗 */}
      <PopoverContent
        side="top"
        align="start"
        sideOffset={8}
        className="w-auto max-w-[calc(100vw-1.5rem)] gap-0 overflow-hidden rounded-xl border border-border/80 bg-popover p-0 shadow-xl ring-0"
      >
        <div className="flex flex-col">
          {canSwitchAgent && (
            <label className="flex items-center gap-3 border-b border-border/60 px-3 py-2 text-xs">
              <span className="shrink-0 text-muted-foreground">当前对话智能体</span>
              <select
                value={conversation.agentIds[0]}
                disabled={busy || disabled}
                onChange={(event) => void changeChatAgent(event.target.value)}
                className="min-w-0 flex-1 cursor-pointer rounded-md border bg-background px-2 py-1 text-sm disabled:opacity-50"
              >
                {chatAgents.map((agent) => (
                  <option key={agent.id} value={agent.id}>
                    {agent.name}{agent.id === botRecord.agentId ? '（Bot 默认）' : ''}
                  </option>
                ))}
              </select>
            </label>
          )}
          <div className="flex h-[264px] min-h-0 max-sm:h-auto max-sm:flex-col">
            {/* 左栏：多节点编排图标轨（对齐 t3code ModelPickerSidebar） */}
            {isMultiNode && (
              <div
                aria-label="编排节点"
                className="flex w-9 shrink-0 flex-col gap-1 overflow-y-auto border-r border-border/70 bg-muted/30 p-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden max-sm:w-full max-sm:flex-row max-sm:border-r-0 max-sm:border-b"
              >
                {targets.map((t) => {
                  const selected = t.key === activeTarget.key
                  return (
                    <button
                      key={t.key}
                      type="button"
                      onClick={() => {
                        setSelectedTargetKey(t.key)
                        setSearchQuery('')
                      }}
                      title={`${t.title}${t.subtitle ? ` · ${t.subtitle}` : ''}${t.resolved.isOverridden ? '（当前对话已覆写）' : ''}`}
                      aria-label={t.title}
                      aria-pressed={selected}
                      className={cn(
                        'relative flex aspect-square w-full shrink-0 cursor-pointer items-center justify-center rounded-md transition-colors outline-none max-sm:size-8 max-sm:w-8',
                        selected
                          ? 'bg-background text-foreground shadow-2xs'
                          : 'text-muted-foreground hover:bg-foreground/[0.08] hover:text-foreground',
                      )}
                    >
                      {selected && (
                        <span
                          aria-hidden="true"
                          className="pointer-events-none absolute right-0.5 h-4 w-[2.5px] rounded-full bg-primary max-sm:right-auto max-sm:bottom-0.5 max-sm:h-[2.5px] max-sm:w-4"
                        />
                      )}
                      <TargetIcon
                        driverKind={t.resolved.driverKind}
                        acpAgentId={t.resolved.acpAgentId}
                        size={15}
                      />
                      {t.resolved.isOverridden && (
                        <span
                          aria-hidden="true"
                          className="absolute top-0.5 left-0.5 size-1.5 rounded-full bg-primary"
                        />
                      )}
                    </button>
                  )
                })}
              </div>
            )}

            {/* 中栏：搜索 + 模型列表（对齐 t3code ModelPickerContent） */}
            <div className="flex min-h-0 w-[216px] flex-col max-sm:h-52 max-sm:w-full">
              {/* 与右栏 header 精确等高的顶部搜索栏 */}
              <div className="shrink-0 px-2.5 pt-2">
                <div className="flex h-7 items-center gap-1.5 border-b border-border/70 pb-1.5">
                  <Search className="size-3 shrink-0 text-muted-foreground" />
                  <input
                    ref={searchRef}
                    type="text"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Escape') {
                        e.preventDefault()
                        setOpen(false)
                      } else if (e.key === 'Enter' && trimmedQuery) {
                        e.preventDefault()
                        const pick =
                          filteredModels.length === 1 ? filteredModels[0].id : trimmedQuery
                        activeTarget.onSelectModel(
                          pick === activeResolved.defaultModelId ? null : pick,
                        )
                        setSearchQuery('')
                      }
                    }}
                    placeholder={
                      isMultiNode ? `搜索 ${activeTarget.title}…` : '搜索模型…'
                    }
                    className="min-w-0 flex-1 bg-transparent text-xs text-foreground placeholder:text-muted-foreground/70 outline-none"
                  />
                </div>
              </div>

              <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-1.5 pt-1.5 pb-1.5 [scrollbar-width:thin]">
                <div className="flex flex-col gap-0.5">
                  {filteredModels.map((model) => {
                    const isSelected = activeResolved.effectiveModelId === model.id
                    const isDefault = activeResolved.defaultModelId === model.id
                    return (
                      <button
                        key={model.id}
                        type="button"
                        disabled={busy}
                        onClick={() => {
                          activeTarget.onSelectModel(isDefault ? null : model.id)
                        }}
                        className={cn(
                          'group flex h-7 w-full shrink-0 cursor-pointer items-center gap-1.5 rounded-md px-2 text-left text-xs transition-colors outline-none',
                          'hover:bg-foreground/[0.08] focus-visible:bg-foreground/[0.08]',
                          isSelected ? 'text-foreground' : 'text-foreground/85',
                        )}
                      >
                        <TargetIcon
                          driverKind={activeResolved.driverKind}
                          acpAgentId={activeResolved.acpAgentId}
                          size={14}
                        />
                        <span
                          className="min-w-0 flex-1 truncate font-normal"
                          title={model.name !== model.id ? `${model.name} (${model.id})` : model.id}
                        >
                          {model.name}
                        </span>
                        {isSelected ? (
                          <Check className="size-3 shrink-0 text-foreground" />
                        ) : isDefault ? (
                          <span className="shrink-0 text-[11px] text-muted-foreground/70">Default</span>
                        ) : null}
                      </button>
                    )
                  })}

                  {trimmedQuery && !exactMatch && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => {
                        activeTarget.onSelectModel(
                          trimmedQuery === activeResolved.defaultModelId ? null : trimmedQuery,
                        )
                        setSearchQuery('')
                      }}
                      className="flex h-7 w-full shrink-0 cursor-pointer items-center gap-1.5 rounded-md px-2 text-left text-xs text-muted-foreground transition-colors hover:bg-foreground/[0.08] hover:text-foreground"
                    >
                      <Cpu className="size-3 shrink-0" />
                      <span className="min-w-0 flex-1 truncate">
                        使用 <code className="font-mono text-foreground">{trimmedQuery}</code>
                      </span>
                    </button>
                  )}

                  {filteredModels.length === 0 && !trimmedQuery && (
                    <div className="px-2 py-2.5 text-[11px] leading-relaxed text-muted-foreground">
                      {emptyModelsNotice ?? '无预设模型，直接输入模型 ID 按 Enter 应用。'}
                    </div>
                  )}
                </div>
              </div>
            </div>

            {/* 右栏：停靠式 Effort 列（对齐 t3code ComposerEffortColumn） */}
            <div className="flex min-h-0 w-36 shrink-0 flex-col border-l border-border/70 bg-muted/40 max-sm:h-auto max-sm:w-full max-sm:border-t max-sm:border-l-0">
              <div className="shrink-0 px-2.5 pt-2">
                <div className="flex h-7 items-center gap-1.5 border-b border-border/70 pb-1.5 text-xs">
                  <span className="shrink-0 text-muted-foreground">Effort</span>
                  <span
                    className="ms-auto min-w-0 truncate text-[11px] text-muted-foreground/80"
                    title={activeModelLabel}
                  >
                    {activeModelLabel}
                  </span>
                </div>
              </div>

              <div
                role="radiogroup"
                aria-label="Effort"
                className="flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto overscroll-contain px-1.5 pt-1.5 pb-1.5 [scrollbar-width:thin]"
              >
                {activeResolved.effortLevels.length === 0 ? (
                  <div className="flex h-7 items-center px-2 text-[11px] text-muted-foreground">
                    No effort levels
                  </div>
                ) : (
                  activeResolved.effortLevels.map((level) => {
                    const isSelected = activeResolved.effectiveEffort === level
                    const isDefault = activeResolved.defaultEffort === level
                    return (
                      <button
                        key={level}
                        type="button"
                        role="radio"
                        aria-checked={isSelected}
                        disabled={busy}
                        onClick={() => activeTarget.onSelectEffort(isDefault ? null : level)}
                        className="flex h-7 w-full shrink-0 cursor-pointer items-center gap-1.5 rounded-md px-2 text-left text-xs text-foreground outline-none transition-colors hover:bg-foreground/[0.09] focus-visible:bg-foreground/[0.09] disabled:opacity-50"
                      >
                        <span className="min-w-0 flex-1 truncate">{formatEffortLabel(level)}</span>
                        {isSelected ? (
                          <Check className="size-3 shrink-0 text-foreground" />
                        ) : isDefault ? (
                          <span className="shrink-0 text-[11px] text-muted-foreground/70">Default</span>
                        ) : null}
                      </button>
                    )
                  })
                )}
              </div>
            </div>
          </div>

          {/* 底部停靠栏（对齐 t3code ComposerPickerFooter） */}
          <div className="flex items-center justify-between gap-2 border-t border-border/70 bg-muted/40 px-2.5 py-1.5 text-[11px]">
            <span className="min-w-0 truncate text-muted-foreground">
              {inWorkflowDispatch
                ? isMultiNode
                  ? `${activeTarget.title}${activeTarget.subtitle ? ` · ${activeTarget.subtitle}` : ''} · 仅当前对话`
                  : '仅当前对话生效，不改原编排'
                : `${activeTarget.title} · 仅当前对话`}
            </span>

            <div className="flex shrink-0 items-center gap-0.5">
              {activeTarget.instanceId && (
                <button
                  type="button"
                  disabled={activeProbing}
                  onClick={() => void probeInstance(activeTarget.instanceId!)}
                  className="inline-flex h-6 cursor-pointer items-center gap-1 rounded-md px-1.5 text-[11px] text-muted-foreground transition-colors hover:bg-foreground/[0.09] hover:text-foreground disabled:opacity-50"
                >
                  <RefreshCw className={cn('size-3', activeProbing && 'animate-spin')} />
                  <span>{activeProbing ? '探测中' : '刷新'}</span>
                </button>
              )}

              {activeResolved.isOverridden && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={activeTarget.onReset}
                  className="inline-flex h-6 cursor-pointer items-center gap-1 rounded-md px-1.5 text-[11px] text-muted-foreground transition-colors hover:bg-foreground/[0.09] hover:text-foreground disabled:opacity-50"
                >
                  <RotateCcw className="size-3" />
                  <span>默认</span>
                </button>
              )}

              {isMultiNode && boundWorkflowId && overriddenCount > 1 && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void persistOverrides(
                      clearAllWorkflowRuntimeOverrides(
                        conversation.runtimeOverrides,
                        boundWorkflowId,
                      ),
                    )
                  }
                  className="inline-flex h-6 cursor-pointer items-center gap-1 rounded-md px-1.5 text-[11px] text-muted-foreground transition-colors hover:bg-foreground/[0.09] hover:text-foreground disabled:opacity-50"
                >
                  <span>全部恢复</span>
                </button>
              )}
            </div>
          </div>
        </div>
      </PopoverContent>
    </Popover>
  )
}
