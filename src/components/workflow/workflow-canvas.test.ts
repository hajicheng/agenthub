import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { createElement, type ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { WorkflowNode, WorkflowNodeData } from '@/lib/workflow-model'
import type { WorkflowSnapshot } from '@/lib/ws/workflow-ws-service'
import type { useWorkflowStore } from '@/stores/workflow-store'

import { ProviderLogo } from './provider-logo'
import { ExternalAgentChoices } from './workflow-context-menu'
import { WorkflowEdgeComponent } from './workflow-edge'
import { WorkflowNodeEditDock } from './workflow-node-edit-dock'

const harness = vi.hoisted(() => ({
  state: {} as ReturnType<typeof useWorkflowStore.getState>,
  options: new Map<string, () => void>(),
}))

vi.mock('@/stores/workflow-store', async (importOriginal) => {
  const { useWorkflowStore: store } = await importOriginal<typeof import('@/stores/workflow-store')>()
  harness.state = store.getInitialState()
  return {
    useWorkflowStore: Object.assign(
      <T>(selector: (state: typeof harness.state) => T) => selector(harness.state),
      { getState: () => harness.state },
    ),
  }
})

vi.mock('@xyflow/react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@xyflow/react')>()
  return {
    ...actual,
    EdgeLabelRenderer: ({ children }: { children: ReactNode }) => children,
    useReactFlow: () => ({}),
    useViewport: () => ({ x: 0, y: 0, zoom: 1 }),
    useInternalNode: () => ({ measured: { width: 260, height: 100 }, internals: { positionAbsolute: { x: 0, y: 0 } } }),
  }
})

vi.mock('@/components/ui/popover', async () => {
  const { Children, isValidElement, createElement } = await import('react')

  function registerOptions(children: ReactNode) {
    Children.forEach(children, (child) => {
      if (!isValidElement<{ children?: ReactNode; onClick?: () => void }>(child)) return
      if (child.type === 'button' && typeof child.props.children === 'string' && child.props.onClick) {
        harness.options.set(child.props.children, child.props.onClick)
      }
      registerOptions(child.props.children)
    })
  }

  return {
    Popover: ({ children }: { children: ReactNode }) => children,
    PopoverTrigger: ({ children, title, 'aria-label': label }: { children: ReactNode; title: string; 'aria-label': string }) =>
      createElement('button', { 'aria-label': label, title }, children),
    PopoverContent: ({ children }: { children: ReactNode }) => {
      registerOptions(children)
      return children
    },
  }
})

const workflow = { id: 'workflow', name: 'Workflow', description: '', nodes: [], edges: [], updatedAt: 0 }

function makeSnapshot(): WorkflowSnapshot {
  return {
    workflow, revision: 0, eventId: 'event-1', activeRun: null, runs: [], nodeRuns: [],
    approvals: [], logs: {}, availableAgents: [], providerSnapshots: [], externalCatalog: [],
  }
}

describe('Phase B canvas components', () => {
  beforeEach(() => {
    harness.options.clear()
    harness.state = { ...harness.state, runtime: makeSnapshot(), syncState: 'ready' }
  })

  it('lists enabled external Agents without builtin, custom, mock, or search controls', () => {
    const runtime = makeSnapshot()
    runtime.availableAgents = [
      { id: 'builtin', name: '内置角色', adapterName: 'codex', isBuiltin: true, providerOptions: {} },
      { id: 'custom', name: '自建角色', adapterName: 'custom', providerOptions: {} },
      { id: 'mock', name: 'Mock Agent', adapterName: 'mock', providerOptions: {} },
    ]
    const externalEntry = {
      agentId: null, providerInstanceId: 'enabled', name: '本机 Codex', displayName: '本机 Codex',
      driverKind: 'codex', snapshot: null, providerOptions: {},
    }
    runtime.externalCatalog = [
      externalEntry,
      { ...externalEntry, name: '已停用驱动', providerInstanceId: 'disabled' },
      ...runtime.availableAgents.map(({ id, name, adapterName }) => ({ ...externalEntry, name, agentId: id,
        driverKind: adapterName ?? 'codex', providerInstanceId: null })),
    ]
    runtime.providerSnapshots = [{ id: 'disabled', enabled: false, snapshot: null }]
    harness.state.runtime = runtime

    const html = renderToStaticMarkup(createElement(ExternalAgentChoices, { onPick: vi.fn(), onConfigure: vi.fn() }))
    expect(html).toContain('本机 Codex')
    expect(html).toContain('/icons/skills/codex.svg')
    expect(html).toContain('配置本机 Agent…')
    for (const hidden of ['内置角色', '自建角色', 'Mock Agent', '已停用驱动', '<input', 'role="searchbox"']) {
      expect(html).not.toContain(hidden)
    }
  })

  it('shows effort controls only for the active model and applies model and effort choices', () => {
    let node: WorkflowNode = {
      id: 'node', type: 'workflowNode', position: { x: 0, y: 0 },
      data: { title: 'Agent', kind: 'agent', description: '', agentId: 'agent', providerInstanceId: 'provider', modelId: 'plain' },
    }
    harness.state.runtime = {
      ...makeSnapshot(),
      availableAgents: [{ id: 'agent', name: 'Agent', providerInstanceId: 'provider', providerOptions: {} }],
      providerSnapshots: [{ id: 'provider', snapshot: { models: [
        { id: 'plain', name: '基础模型' },
        { id: 'reasoner', name: '推理模型', effortLevels: ['low', 'high'] },
      ] } }],
    }
    const update = vi.fn((id: string, patch: Partial<WorkflowNodeData>) => {
      if (id === node.id) node = { ...node, data: { ...node.data, ...patch } }
    })
    harness.state.updateNodeData = update
    const render = () => renderToStaticMarkup(createElement(WorkflowNodeEditDock, { node, workflowId: workflow.id }))

    expect(render()).not.toContain('aria-label="选择推理程度"')
    harness.options.get('推理模型')?.()
    expect(update).toHaveBeenCalledWith('node', { modelId: 'reasoner' })
    const reasoner = render()
    expect(reasoner).toContain('aria-label="选择推理程度"')
    expect(reasoner).toContain('value="reasoner"')
    harness.options.get('high')?.()
    expect(update).toHaveBeenLastCalledWith('node', { providerOptions: { reasoningEffort: 'high' } })
    expect(render()).toContain('title="high"')
  })

  it('shows an unauthenticated hint in the model popover when probe returned no models', () => {
    const node: WorkflowNode = {
      id: 'node', type: 'workflowNode', position: { x: 0, y: 0 },
      data: { title: 'Codex', kind: 'agent', description: '', agentId: 'agent', providerInstanceId: 'provider' },
    }
    harness.state.runtime = {
      ...makeSnapshot(),
      availableAgents: [{ id: 'agent', name: 'Codex', providerInstanceId: 'provider', providerOptions: {} }],
      providerSnapshots: [{ id: 'provider', snapshot: { status: 'unauthenticated', models: [] } }],
    }
    const html = renderToStaticMarkup(createElement(WorkflowNodeEditDock, { node, workflowId: workflow.id }))
    expect(html).toContain('Provider 未认证')
  })

  it('forces dark-canvas inversion for monochrome logos', () => {
    function image(driverKind: string, forceDark: boolean) {
      const html = renderToStaticMarkup(createElement(ProviderLogo, { driverKind, forceDark }))
      return html.match(/<img[^>]+>/)?.[0] ?? ''
    }
    expect(image('cursor', true)).toMatch(/class="[^"]*\binvert\b/)
    expect(image('cursor', true)).not.toContain('dark:invert')
    expect(image('cursor', false)).toContain('dark:invert')
    expect(image('claude-code-cli', true)).toContain('/icons/skills/claude.svg')
    expect(image('claude-code-cli', true)).not.toContain('invert')
  })

  it('elevates edge label renderer and delete button above selected edge SVGs', () => {
    const css = readFileSync(resolve(process.cwd(), 'src/components/workflow/workflow-canvas.css'), 'utf8')
    const match = css.match(/\.react-flow__edgelabel-renderer\s*\{[^}]*z-index:\s*(\d+)/)
    expect(Number(match?.[1] ?? 0)).toBeGreaterThanOrEqual(1002)

    const html = renderToStaticMarkup(
      createElement(WorkflowEdgeComponent, {
        id: 'edge-1',
        source: 'n1',
        target: 'n2',
        sourceX: 0,
        sourceY: 0,
        targetX: 120,
        targetY: 40,
        sourcePosition: 'right' as never,
        targetPosition: 'left' as never,
        selected: true,
        markerStart: undefined,
        markerEnd: undefined,
        interactionWidth: 20,
      }),
    )
    expect(html).toContain('aria-label="删除连线"')
    expect(html).toContain('z-index:1002')
    expect(html).toContain('nodrag nopan nokey')
  })
})
