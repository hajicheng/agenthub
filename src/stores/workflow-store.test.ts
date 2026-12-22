import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { createTemplateWorkflow, useWorkflowStore } from './workflow-store'
import { useAppStore } from './app-store'

describe('workflow-store', () => {
  afterEach(() => vi.unstubAllGlobals())

  beforeEach(() => {
    const initial = createTemplateWorkflow('wf-test')
    useWorkflowStore.setState({
      hydrated: true,
      workflows: { [initial.id]: initial },
      activeWorkflowId: initial.id,
      selectedNodeId: null,
      inspectorOpen: false,
      conversationContextId: null,
      tool: 'move',
      snapEnabled: true,
      shortcutHelpOpen: false,
      past: [],
      future: [],
    })
  })

  it('adds, updates, duplicates, and deletes nodes with undo/redo support', () => {
    const store = useWorkflowStore.getState()
    const initialCount = store.workflows['wf-test'].nodes.length

    const nodeId = store.addNode('agent', { x: 104, y: 104 })
    expect(useWorkflowStore.getState().workflows['wf-test'].nodes).toHaveLength(initialCount + 1)

    useWorkflowStore.getState().updateNodeData(nodeId, { title: '代码评审 Agent' })
    const updated = useWorkflowStore
      .getState()
      .workflows['wf-test'].nodes.find((n) => n.id === nodeId)
    expect(updated?.data.title).toBe('代码评审 Agent')

    const copyId = useWorkflowStore.getState().duplicateNode(nodeId)
    expect(copyId).toBeTruthy()
    expect(useWorkflowStore.getState().workflows['wf-test'].nodes).toHaveLength(initialCount + 2)

    useWorkflowStore.getState().undo()
    expect(useWorkflowStore.getState().workflows['wf-test'].nodes).toHaveLength(initialCount + 1)

    useWorkflowStore.getState().redo()
    expect(useWorkflowStore.getState().workflows['wf-test'].nodes).toHaveLength(initialCount + 2)

    useWorkflowStore.getState().deleteNode(nodeId)
    expect(useWorkflowStore.getState().workflows['wf-test'].nodes).toHaveLength(initialCount + 1)
  })

  it('starts blank and preserves the selected Agent and runtime overrides in JSON', () => {
    const store = useWorkflowStore.getState()
    const id = store.createWorkflow()
    expect(useWorkflowStore.getState().workflows[id].nodes).toEqual([])
    const agentId = store.addNode('agent', { x: 10, y: 30 }, {
      title: 'Codex', providerInstanceId: 'provider', modelId: 'fixture-model',
      providerOptions: { reasoningEffort: 'high', acpConfig: { custom: 'value' } }, approvalMode: 'auto',
    })
    expect(useWorkflowStore.getState().selectedNodeId).toBe(agentId)
    expect(useWorkflowStore.getState().inspectorOpen).toBe(false)
    const imported = store.importWorkflowJson(store.exportActiveWorkflowJson())
    expect(imported.ok).toBe(true)
    if (!imported.ok) throw new Error(imported.error)
    expect(useWorkflowStore.getState().workflows[imported.id].nodes[0].data).toMatchObject({
      providerInstanceId: 'provider', modelId: 'fixture-model',
      providerOptions: { reasoningEffort: 'high', acpConfig: { custom: 'value' } }, approvalMode: 'auto',
    })
  })

  it('validates imported workflow JSON with zod', () => {
    const exported = useWorkflowStore.getState().exportActiveWorkflowJson()
    const okResult = useWorkflowStore.getState().importWorkflowJson(exported)
    expect(okResult.ok).toBe(true)

    const badResult = useWorkflowStore.getState().importWorkflowJson('{"invalid": true}')
    expect(badResult.ok).toBe(false)
  })

  it('duplicates a workflow through the server and keeps the conversation context', async () => {
    const source = useWorkflowStore.getState().workflows['wf-test']
    const copy = { ...source, id: 'wf-copy', name: '服务器副本', isDefault: false }
    const fetcher = vi.fn(async () => Response.json({ workflow: copy }, { status: 201 }))
    vi.stubGlobal('fetch', fetcher)
    await useWorkflowStore.getState().openConversationWorkflow(source.id, 'conv-1')
    await useWorkflowStore.getState().duplicateWorkflow(source.id, 'conv-1')
    expect(fetcher).toHaveBeenCalledWith('/api/workflows/wf-test/duplicate', expect.objectContaining({
      method: 'POST', body: JSON.stringify({ name: `${source.name} 副本`, bindConversationId: 'conv-1' }),
    }))
    expect(useWorkflowStore.getState().activeWorkflowId).toBe(copy.id)
    expect(useWorkflowStore.getState().conversationContextId).toBe('conv-1')
  })

  it.each(['switch', 'create', 'import', 'delete'] as const)(
    'clears the conversation and inspector when leaving the active workflow by %s',
    async (action) => {
      const store = useWorkflowStore.getState()
      const source = store.workflows['wf-test']
      const other = createTemplateWorkflow('wf-other')
      useWorkflowStore.setState({ workflows: { [source.id]: source, [other.id]: other } })
      await store.openConversationWorkflow(source.id, 'conv-1')
      store.setSelectedNodeId('node-start')
      if (action === 'switch') store.setActiveWorkflow(other.id)
      if (action === 'create') store.createWorkflow()
      if (action === 'import') store.importWorkflowJson(store.exportActiveWorkflowJson())
      if (action === 'delete') store.deleteWorkflow(source.id)
      expect(useWorkflowStore.getState()).toMatchObject({
        conversationContextId: null, selectedNodeId: null, inspectorOpen: false,
      })
    },
  )

  it.each(['reset', 'undo', 'redo', 'delete'] as const)(
    'closes the inspector on %s and keeps the context for the same workflow',
    async (action) => {
      const store = useWorkflowStore.getState()
      await store.openConversationWorkflow('wf-test', 'conv-1')
      store.addNode('start')
      if (action === 'redo') store.undo()
      store.setSelectedNodeId('node-start')
      if (action === 'reset') store.resetActiveWorkflowToTemplate()
      if (action === 'undo') store.undo()
      if (action === 'redo') store.redo()
      if (action === 'delete') store.deleteNode('node-start')
      expect(useWorkflowStore.getState()).toMatchObject({
        conversationContextId: 'conv-1', selectedNodeId: null, inspectorOpen: false,
      })
    },
  )

  it('starts a fresh node run in the bound conversation with optional input', async () => {
    const store = useWorkflowStore.getState()
    const command = vi.fn(async () => undefined)
    await store.openConversationWorkflow('wf-test', 'conv-1')
    useWorkflowStore.setState({ workflowCommand: command })
    try {
      await store.runNode('new-node', { text: 'current input' })
      expect(command).toHaveBeenCalledWith('node.run', {
        nodeId: 'new-node', conversationId: 'conv-1', inputOverride: { text: 'current input' },
        idempotencyKey: expect.any(String),
      })
      store.createWorkflow()
      await store.runNode('another-node')
      expect(command).toHaveBeenLastCalledWith('node.run', {
        nodeId: 'another-node', idempotencyKey: expect.any(String),
      })
    } finally {
      useWorkflowStore.setState({ workflowCommand: store.workflowCommand })
    }
  })

  it('refuses a conversation-bound copy once the canvas has changed workflows', async () => {
    const store = useWorkflowStore.getState()
    await store.openConversationWorkflow('wf-test', 'conv-1')
    const other = store.createWorkflow()
    const fetcher = vi.fn()
    vi.stubGlobal('fetch', fetcher)
    await expect(store.duplicateWorkflow(other, 'conv-1')).rejects.toThrow('关联会话')
    expect(fetcher).not.toHaveBeenCalled()
  })

  it('makes a newly created workflow agent available in chat immediately', async () => {
    const agent = { id: 'ag-wb', name: 'WorkBuddy', adapterName: 'external', providerInstanceId: 'pi-wb' }
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(Response.json({ agent }))
      .mockResolvedValueOnce(Response.json({ agents: [agent] })))
    await useWorkflowStore.getState().addExternalAgent({
      name: agent.name, displayName: agent.name, driverKind: 'workbuddy',
      agentId: null, providerInstanceId: 'pi-wb', snapshot: null, providerOptions: {},
    }, { x: 0, y: 0 })
    expect(useAppStore.getState().agents[agent.id]?.name).toBe('WorkBuddy')
    expect(useAppStore.getState().providerIcons['pi-wb']).toBe('workbuddy')
  })

  it('omits provider options for an external Agent that only has blank defaults', async () => {
    await useWorkflowStore.getState().addExternalAgent({
      name: 'Cursor', displayName: 'Cursor', driverKind: 'cursor',
      agentId: 'ag-cursor', providerInstanceId: 'pi-cursor', snapshot: null,
      providerOptions: { reasoningEffort: '  ', interactionMode: '', acpConfig: {} },
    }, { x: 0, y: 0 })
    const state = useWorkflowStore.getState()
    const node = state.workflows[state.activeWorkflowId].nodes.find((item) => item.id === state.selectedNodeId)
    expect(node?.data.agentId).toBe('ag-cursor')
    expect(node?.data.providerOptions).toBeUndefined()
  })

  it('prevents self-connections and duplicate edges', () => {
    const beforeEdges = useWorkflowStore.getState().workflows['wf-test'].edges.length
    useWorkflowStore.getState().onConnect({
      source: 'node-start',
      target: 'node-start',
      sourceHandle: null,
      targetHandle: null,
    })
    expect(useWorkflowStore.getState().workflows['wf-test'].edges).toHaveLength(beforeEdges)

    useWorkflowStore.getState().onConnect({
      source: 'node-start',
      target: 'node-planner',
      sourceHandle: null,
      targetHandle: null,
    })
    expect(useWorkflowStore.getState().workflows['wf-test'].edges).toHaveLength(beforeEdges)
  })

  it('clears stale node selection and inspector when reconnecting to a workflow', () => {
    const store = useWorkflowStore.getState()
    store.setSelectedNodeId('node-start')
    expect(useWorkflowStore.getState().selectedNodeId).toBe('node-start')
    expect(useWorkflowStore.getState().inspectorOpen).toBe(true)
    expect(useWorkflowStore.getState().workflows['wf-test'].nodes.some((n) => n.selected)).toBe(true)

    const disconnect = store.connectWorkflow('wf-test')
    try {
      expect(useWorkflowStore.getState().selectedNodeId).toBeNull()
      expect(useWorkflowStore.getState().inspectorOpen).toBe(false)
      expect(useWorkflowStore.getState().workflows['wf-test'].nodes.some((n) => n.selected)).toBe(false)
    } finally {
      disconnect()
    }
  })
})
