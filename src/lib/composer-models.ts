import type {
  AgentRow,
  ConversationRuntimeOverrides,
  RuntimeModelOverride,
} from '@/db/schema'
import type { WorkflowProviderProbe } from '@/lib/ws/workflow-ws-service'
import type { ModelProvider } from '@/shared/types'

export interface ModelChoice {
  id: string
  name: string
  isDefault?: boolean
  effortLevels?: string[]
  defaultReasoningEffort?: string
}

export interface ResolvedModelState {
  models: ModelChoice[]
  defaultModelId: string | null
  effectiveModelId: string | null
  overriddenModelId: string | null
  effortLevels: string[]
  defaultEffort: string | null
  effectiveEffort: string | null
  overriddenEffort: string | null
  isOverridden: boolean
  driverKind: string | undefined
  acpAgentId: string | null
}

const BUILTIN_PROVIDER_MODELS: Record<ModelProvider, readonly ModelChoice[]> = {
  deepseek: [
    { id: 'deepseek-v4-flash', name: 'DeepSeek V4 Flash' },
    { id: 'deepseek-v4', name: 'DeepSeek V4' },
    { id: 'deepseek-chat', name: 'DeepSeek Chat' },
    { id: 'deepseek-reasoner', name: 'DeepSeek Reasoner' },
  ],
  anthropic: [
    { id: 'claude-opus-4-7', name: 'Claude Opus 4.7' },
    { id: 'claude-sonnet-4-6', name: 'Claude Sonnet 4.6' },
    { id: 'claude-opus-4-6', name: 'Claude Opus 4.6' },
    { id: 'claude-sonnet-4-5', name: 'Claude Sonnet 4.5' },
    { id: 'claude-haiku-4-5-20251001', name: 'Claude Haiku 4.5' },
  ],
  openai: [
    { id: 'gpt-4o', name: 'GPT-4o' },
    { id: 'gpt-4o-mini', name: 'GPT-4o Mini' },
    { id: 'o1', name: 'o1' },
    { id: 'o1-mini', name: 'o1-mini' },
  ],
  'volcano-ark': [
    { id: 'doubao-seed-2-0-lite-260428', name: 'Doubao Seed 2.0 Lite' },
    { id: 'doubao-1-5-pro-256k', name: 'Doubao 1.5 Pro 256K' },
    { id: 'doubao-pro-128k', name: 'Doubao Pro 128K' },
  ],
  'openai-compatible': [],
}

const EFFORT_LABELS: Record<string, string> = {
  off: 'Off',
  none: 'Off',
  minimal: 'Minimal',
  low: 'Low',
  medium: 'Medium',
  high: 'High',
  xhigh: 'Extra High',
  max: 'Max',
  ultra: 'Ultra',
}

export function formatEffortLabel(level: string): string {
  return EFFORT_LABELS[level.toLowerCase()] ?? level
}

export function isExternalAdapter(agent: Pick<AgentRow, 'adapterName' | 'providerInstanceId'>): boolean {
  return (
    Boolean(agent.providerInstanceId) ||
    !['custom', 'claude-code', 'mock'].includes(agent.adapterName)
  )
}

export function resolveAgentModelState(params: {
  agent: Pick<AgentRow, 'adapterName' | 'providerInstanceId' | 'providerOptions' | 'modelId' | 'modelProvider'>
  snapshot?: WorkflowProviderProbe | null
  driverKind?: string
  acpAgentId?: string | null
  baseModelId?: string | null
  baseEffort?: string | null
  override?: RuntimeModelOverride | null
}): ResolvedModelState {
  const { agent, snapshot, driverKind, acpAgentId, baseModelId, baseEffort, override } = params
  const external = isExternalAdapter(agent)

  const rawModels: ModelChoice[] = external
    ? (snapshot?.models ?? []).map((m) => ({
        id: m.id,
        name: m.name || m.id,
        isDefault: m.isDefault,
        effortLevels: m.effortLevels,
        defaultReasoningEffort: m.defaultReasoningEffort ?? undefined,
      }))
    : agent.adapterName === 'claude-code'
      ? [...BUILTIN_PROVIDER_MODELS.anthropic]
      : agent.modelProvider
        ? [...(BUILTIN_PROVIDER_MODELS[agent.modelProvider] ?? [])]
        : []

  const snapshotDefault = rawModels.find((m) => m.isDefault)?.id ?? null
  const defaultModelId =
    (baseModelId && baseModelId.trim()) ||
    (agent.modelId && agent.modelId.trim()) ||
    snapshotDefault ||
    null

  const overriddenModelId = override?.modelId?.trim() || null
  const effectiveModelId = overriddenModelId || defaultModelId

  // Ensure configured default / active override always appear in the dropdown
  const models = [...rawModels]
  for (const id of [defaultModelId, overriddenModelId]) {
    if (id && !models.some((m) => m.id === id)) {
      models.unshift({ id, name: id })
    }
  }

  const activeModel = models.find((m) => m.id === effectiveModelId)
  const effortLevels = activeModel?.effortLevels ?? snapshot?.effortLevels ?? []

  const agentEffort =
    typeof agent.providerOptions?.reasoningEffort === 'string'
      ? agent.providerOptions.reasoningEffort.trim() || null
      : null
  const defaultEffort =
    (baseEffort && baseEffort.trim()) ||
    agentEffort ||
    activeModel?.defaultReasoningEffort ||
    null

  const overriddenEffort = override?.reasoningEffort?.trim() || null
  const effectiveEffort = overriddenEffort || defaultEffort

  return {
    models,
    defaultModelId,
    effectiveModelId,
    overriddenModelId,
    effortLevels,
    defaultEffort,
    effectiveEffort,
    overriddenEffort,
    isOverridden: Boolean(overriddenModelId || overriddenEffort),
    driverKind: driverKind ?? (external && agent.adapterName !== 'external' ? agent.adapterName : undefined),
    acpAgentId: acpAgentId ?? null,
  }
}

function cleanEntry(entry: RuntimeModelOverride): RuntimeModelOverride | null {
  const next: RuntimeModelOverride = {}
  if (entry.modelId && entry.modelId.trim()) next.modelId = entry.modelId.trim()
  if (entry.reasoningEffort && entry.reasoningEffort.trim()) {
    next.reasoningEffort = entry.reasoningEffort.trim()
  }
  return Object.keys(next).length > 0 ? next : null
}

function pruneOverrides(next: ConversationRuntimeOverrides): ConversationRuntimeOverrides {
  const out: ConversationRuntimeOverrides = {}
  if (next.agents && Object.keys(next.agents).length > 0) {
    out.agents = next.agents
  }
  if (next.workflowNodes && Object.keys(next.workflowNodes).length > 0) {
    out.workflowNodes = next.workflowNodes
  }
  return out
}

export function setAgentRuntimeOverride(
  current: ConversationRuntimeOverrides | undefined,
  agentId: string,
  patch: RuntimeModelOverride,
): ConversationRuntimeOverrides {
  const prevAgents = { ...(current?.agents ?? {}) }
  const merged = cleanEntry({ ...(prevAgents[agentId] ?? {}), ...patch })
  if (merged) {
    prevAgents[agentId] = merged
  } else {
    delete prevAgents[agentId]
  }
  return pruneOverrides({ ...current, agents: prevAgents })
}

export function clearAgentRuntimeOverride(
  current: ConversationRuntimeOverrides | undefined,
  agentId: string,
): ConversationRuntimeOverrides {
  const prevAgents = { ...(current?.agents ?? {}) }
  delete prevAgents[agentId]
  return pruneOverrides({ ...current, agents: prevAgents })
}

export function setWorkflowNodeRuntimeOverride(
  current: ConversationRuntimeOverrides | undefined,
  workflowId: string,
  nodeId: string,
  patch: RuntimeModelOverride,
): ConversationRuntimeOverrides {
  const prevWf = { ...(current?.workflowNodes ?? {}) }
  const prevNodes = { ...(prevWf[workflowId] ?? {}) }
  const merged = cleanEntry({ ...(prevNodes[nodeId] ?? {}), ...patch })
  if (merged) {
    prevNodes[nodeId] = merged
  } else {
    delete prevNodes[nodeId]
  }
  if (Object.keys(prevNodes).length > 0) {
    prevWf[workflowId] = prevNodes
  } else {
    delete prevWf[workflowId]
  }
  return pruneOverrides({ ...current, workflowNodes: prevWf })
}

export function clearWorkflowNodeRuntimeOverride(
  current: ConversationRuntimeOverrides | undefined,
  workflowId: string,
  nodeId: string,
): ConversationRuntimeOverrides {
  const prevWf = { ...(current?.workflowNodes ?? {}) }
  const prevNodes = { ...(prevWf[workflowId] ?? {}) }
  delete prevNodes[nodeId]
  if (Object.keys(prevNodes).length > 0) {
    prevWf[workflowId] = prevNodes
  } else {
    delete prevWf[workflowId]
  }
  return pruneOverrides({ ...current, workflowNodes: prevWf })
}

export function clearAllWorkflowRuntimeOverrides(
  current: ConversationRuntimeOverrides | undefined,
  workflowId: string,
): ConversationRuntimeOverrides {
  const prevWf = { ...(current?.workflowNodes ?? {}) }
  delete prevWf[workflowId]
  return pruneOverrides({ ...current, workflowNodes: prevWf })
}
