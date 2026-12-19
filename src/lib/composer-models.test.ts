import { describe, expect, it } from 'vitest'

import type { AgentRow } from '@/db/schema'
import {
  clearAgentRuntimeOverride,
  clearAllWorkflowRuntimeOverrides,
  clearWorkflowNodeRuntimeOverride,
  formatEffortLabel,
  resolveAgentModelState,
  setAgentRuntimeOverride,
  setWorkflowNodeRuntimeOverride,
} from '@/lib/composer-models'

function makeAgent(partial: Partial<AgentRow> = {}): AgentRow {
  return {
    id: 'ag_1',
    name: 'Test Agent',
    avatar: 'A',
    description: '',
    capabilities: [],
    systemPrompt: '',
    adapterName: 'custom',
    modelProvider: 'deepseek',
    modelId: 'deepseek-v4-flash',
    apiKey: null,
    apiBaseUrl: null,
    toolNames: [],
    isBuiltin: false,
    isOrchestrator: false,
    supportsVision: true,
    createdAt: 1,
    ...partial,
  }
}

describe('resolveAgentModelState', () => {
  it('resolves built-in provider presets and applies conversation override', () => {
    const agent = makeAgent()
    const base = resolveAgentModelState({ agent })
    expect(base.defaultModelId).toBe('deepseek-v4-flash')
    expect(base.effectiveModelId).toBe('deepseek-v4-flash')
    expect(base.isOverridden).toBe(false)
    expect(base.models.some((m) => m.id === 'deepseek-reasoner')).toBe(true)

    const overridden = resolveAgentModelState({
      agent,
      override: { modelId: 'deepseek-reasoner' },
    })
    expect(overridden.effectiveModelId).toBe('deepseek-reasoner')
    expect(overridden.overriddenModelId).toBe('deepseek-reasoner')
    expect(overridden.isOverridden).toBe(true)
  })

  it('resolves external provider probed models, workflow node base, and effort levels', () => {
    const agent = makeAgent({
      adapterName: 'external',
      providerInstanceId: 'pi_codex',
      modelProvider: null,
      modelId: null,
    })
    const snapshot = {
      status: 'ready' as const,
      models: [
        {
          id: 'gpt-5.3-codex',
          name: 'GPT-5.3 Codex',
          isDefault: true,
          effortLevels: ['low', 'medium', 'high', 'xhigh'],
          defaultReasoningEffort: 'medium',
        },
        {
          id: 'gpt-5.4',
          name: 'GPT-5.4',
          effortLevels: ['low', 'high'],
        },
      ],
    }

    const fromNode = resolveAgentModelState({
      agent,
      snapshot,
      driverKind: 'codex',
      baseModelId: 'gpt-5.3-codex',
      baseEffort: 'medium',
      override: { modelId: 'gpt-5.4', reasoningEffort: 'high' },
    })
    expect(fromNode.defaultModelId).toBe('gpt-5.3-codex')
    expect(fromNode.effectiveModelId).toBe('gpt-5.4')
    expect(fromNode.effortLevels).toEqual(['low', 'high'])
    expect(fromNode.effectiveEffort).toBe('high')
    expect(fromNode.isOverridden).toBe(true)
  })
})

describe('runtime override immutable helpers', () => {
  it('updates and prunes agent and workflow node overrides independently', () => {
    let state = setAgentRuntimeOverride(undefined, 'ag_1', { modelId: 'gpt-5.4', reasoningEffort: 'high' })
    expect(state).toEqual({ agents: { ag_1: { modelId: 'gpt-5.4', reasoningEffort: 'high' } } })

    state = setWorkflowNodeRuntimeOverride(state, 'wf_1', 'node_a', { modelId: 'claude-sonnet-4-6' })
    state = setWorkflowNodeRuntimeOverride(state, 'wf_1', 'node_b', { reasoningEffort: 'max' })
    expect(state.workflowNodes?.wf_1).toEqual({
      node_a: { modelId: 'claude-sonnet-4-6' },
      node_b: { reasoningEffort: 'max' },
    })

    state = clearWorkflowNodeRuntimeOverride(state, 'wf_1', 'node_a')
    expect(state.workflowNodes?.wf_1).toEqual({ node_b: { reasoningEffort: 'max' } })

    state = clearAllWorkflowRuntimeOverrides(state, 'wf_1')
    expect(state.workflowNodes).toBeUndefined()
    expect(state.agents?.ag_1?.modelId).toBe('gpt-5.4')

    state = clearAgentRuntimeOverride(state, 'ag_1')
    expect(state).toEqual({})
  })

  it('formats effort labels', () => {
    expect(formatEffortLabel('low')).toBe('Low')
    expect(formatEffortLabel('xhigh')).toBe('Extra High')
    expect(formatEffortLabel('ultra')).toBe('Ultra')
    expect(formatEffortLabel('custom')).toBe('custom')
  })
})
