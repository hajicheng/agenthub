import { z } from 'zod'

import type { WorkflowNodeData } from '@/lib/workflow-model'
import type { WorkflowSnapshot } from '@/lib/ws/workflow-ws-service'
import { useAppStore } from '@/stores/app-store'
import { useWorkflowStore } from '@/stores/workflow-store'

const selectOptionSchema = z.object({
  id: z.string().max(128),
  name: z.string().optional(),
  category: z.string().optional(),
  currentValue: z.string().optional(),
  options: z.array(z.unknown()).optional(),
  select: z.object({ currentValue: z.string().optional(), options: z.array(z.unknown()).optional() }).optional(),
})
const choiceSchema = z.object({ value: z.string().max(128), name: z.string().optional() })
const optionGroupSchema = z.object({ options: z.array(z.unknown()) })

export function providerConfigOptions(snapshot: WorkflowSnapshot['externalCatalog'][number]['snapshot']) {
  return (snapshot?.configOptions ?? []).flatMap((raw) => {
    const result = selectOptionSchema.safeParse(raw)
    if (!result.success) return []
    const option = { ...result.data, ...result.data.select }
    const choices = (option.options ?? []).flatMap((choice) => {
      const group = optionGroupSchema.safeParse(choice)
      return group.success ? group.data.options : [choice]
    }).flatMap((rawChoice) => {
      const choice = choiceSchema.safeParse(rawChoice)
      return choice.success ? [choice.data] : []
    })
    return choices.length ? [{ ...option, choices }] : []
  })
}

export function useWorkflowAgentConfig(data: WorkflowNodeData) {
  const runtime = useWorkflowStore((s) => s.runtime)
  const appAgent = useAppStore((s) => data.agentId ? s.agents[data.agentId] : undefined)
  const agent = runtime?.availableAgents.find((item) => item.id === data.agentId) ?? appAgent
  const catalog = data.agentId ? runtime?.externalCatalog.find((item) => item.agentId === data.agentId) : undefined
  const instanceId = agent ? agent.providerInstanceId ?? catalog?.providerInstanceId : data.providerInstanceId
  const provider = instanceId ? runtime?.providerSnapshots.find((item) => item.id === instanceId) : undefined
  const snapshot = provider?.snapshot ?? catalog?.snapshot ?? null
  const models = snapshot?.models ?? []
  const defaultModelId = agent?.modelId || models.find((model) => model.isDefault)?.id
  const modelId = data.modelId || defaultModelId
  const model = models.find((item) => item.id === modelId)
  const baseEffort = agent?.providerOptions?.reasoningEffort
  const effort = data.providerOptions?.reasoningEffort || (typeof baseEffort === 'string' ? baseEffort : undefined)
    || model?.defaultReasoningEffort
  return { agent, catalog, instanceId, provider, snapshot, models, defaultModelId, modelId, effort,
    effortLevels: model?.effortLevels ?? snapshot?.effortLevels ?? [] }
}
