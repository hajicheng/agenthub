import { beforeEach, describe, expect, it } from 'vitest'

import { createTemplateWorkflow, useWorkflowStore } from './workflow-store'

describe('workflow-store', () => {
  beforeEach(() => {
    const initial = createTemplateWorkflow('wf-test')
    useWorkflowStore.setState({
      hydrated: true,
      workflows: { [initial.id]: initial },
      activeWorkflowId: initial.id,
      selectedNodeId: null,
      tool: 'move',
      snapEnabled: true,
      miniMapOpen: false,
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

  it('validates imported workflow JSON with zod', () => {
    const exported = useWorkflowStore.getState().exportActiveWorkflowJson()
    const okResult = useWorkflowStore.getState().importWorkflowJson(exported)
    expect(okResult.ok).toBe(true)

    const badResult = useWorkflowStore.getState().importWorkflowJson('{"invalid": true}')
    expect(badResult.ok).toBe(false)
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
})
