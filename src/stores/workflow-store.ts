'use client'

import {
  addEdge,
  type Connection,
  type EdgeChangeset,
  type NodeChangeset,
} from '@xyflow/react'
import { nanoid } from 'nanoid'
import { create } from 'zustand'

import {
  persistedStoreSchema, workflowDocumentSchema, type CanvasTool, type WorkflowDocument,
  type WorkflowEdge, type WorkflowNode, type WorkflowNodeData, type WorkflowNodeKind,
} from '@/lib/workflow-model'

import { appendWorkflowLogs, createWorkflow as createRemote, deleteWorkflow as deleteRemote, listWorkflows,
  WorkflowWsAdapter, type WorkflowSnapshot } from '@/lib/ws/workflow-ws-service'
import type { WebSocketState } from '@/lib/ws/websocket-client'

export type { CanvasTool, WorkflowDocument, WorkflowEdge, WorkflowNode, WorkflowNodeData, WorkflowNodeKind } from '@/lib/workflow-model'

interface HistorySnapshot {
  nodes: WorkflowNode[]
  edges: WorkflowEdge[]
}

const STORAGE_KEY = 'agenthub:workflows:v1'
const MAX_HISTORY = 40

export function createDefaultNodeData(kind: WorkflowNodeKind): WorkflowNodeData {
  switch (kind) {
    case 'start':
      return {
        kind: 'start',
        title: '开始触发',
        description: '接收用户输入或外部触发事件',
        triggerType: 'manual',
        inputPrompt: '输入本次工作流的初始任务目标…',
      }
    case 'agent':
      return {
        kind: 'agent',
        title: 'Agent 执行',
        description: '指派指定 Agent 执行子任务',
        agentId: null,
        prompt: '请基于上游节点输出完成你的职责，并给出结构化结果。',
        allowTools: true,
      }
    case 'condition':
      return {
        kind: 'condition',
        title: '条件分支',
        description: '根据上游结果路由到不同支路',
        expression: "'needsReview' in input and input.needsReview == True",
      }
    case 'output':
      return {
        kind: 'output',
        title: '输出汇总',
        description: '聚合各分支结果并生成最终交付物',
        outputType: 'artifact',
        outputFormat: 'markdown',
      }
    case 'human_gate':
      return {
        kind: 'human_gate',
        title: '人工审批关卡',
        description: '暂停等待人工确认或多选决策后继续',
        gateMode: 'approve',
        gatePrompt: '请确认上游输出是否满足要求？',
        gateOptions: [
          { label: '方案 A', description: '' },
          { label: '方案 B', description: '' },
        ],
        gateMultiSelect: false,
      }
    case 'script':
      return {
        kind: 'script',
        title: '本地脚本',
        description: '在会话 Workspace 沙箱内运行构建或测试命令',
        command: 'echo "tests passed"',
        failOnNonZero: true,
        timeoutSeconds: 300,
      }
    case 'loop':
      return {
        kind: 'loop',
        title: '闭环循环',
        description: '受最大迭代次数保护的「编码→跑测→修复」闭环',
        expression: 'False',
        maxIterations: 3,
      }
    case 'sub_workflow':
      return {
        kind: 'sub_workflow',
        title: '子工作流',
        description: '调用另一条可复用工作流并汇总输出',
        subWorkflowId: null,
        subWorkflowInput: '',
      }
  }
}

export function createTemplateWorkflow(id = 'wf-default'): WorkflowDocument {
  return {
    id,
    name: '多 Agent 协作研发流',
    description: '需求拆解 → 条件路由 → 前后端并行开发 → 汇总交付',
    updatedAt: Date.now(),
    nodes: [
      {
        id: 'node-start',
        type: 'workflowNode',
        position: { x: 52, y: 208 },
        data: {
          kind: 'start',
          title: '需求输入',
          description: '接收产品需求与背景上下文',
          triggerType: 'message',
          inputPrompt: '输入新功能需求描述、目标用户与约束条件',
        },
      },
      {
        id: 'node-planner',
        type: 'workflowNode',
        position: { x: 390, y: 208 },
        data: {
          kind: 'agent',
          title: '架构与需求分析',
          description: '拆解子任务、定义接口契约与验收标准',
          agentId: null,
          prompt: '分析用户输入，拆解前端与后端任务，并评估是否需要并行实施。',
          allowTools: true,
        },
      },
      {
        id: 'node-condition',
        type: 'workflowNode',
        position: { x: 728, y: 208 },
        data: {
          kind: 'condition',
          title: '是否并行研发',
          description: '按复杂度决定并行或多阶段执行',
          expression: "'subtasks' in input and len(input.subtasks) > 1",
        },
      },
      {
        id: 'node-frontend',
        type: 'workflowNode',
        position: { x: 1092, y: 78 },
        data: {
          kind: 'agent',
          title: '前端实现 Agent',
          description: '负责页面交互、状态管理与样式还原',
          agentId: null,
          prompt: '根据接口契约实现 React 组件与交互状态，并补充类型校验。',
          allowTools: true,
        },
      },
      {
        id: 'node-backend',
        type: 'workflowNode',
        position: { x: 1092, y: 338 },
        data: {
          kind: 'agent',
          title: '后端实现 Agent',
          description: '负责 API 路由、数据校验与持久化',
          agentId: null,
          prompt: '根据接口契约实现服务端接口与单测，确保边界校验完整。',
          allowTools: true,
        },
      },
      {
        id: 'node-output',
        type: 'workflowNode',
        position: { x: 1456, y: 208 },
        data: {
          kind: 'output',
          title: '产物汇总交付',
          description: '合并实现结果并输出交付说明',
          outputType: 'artifact',
          outputFormat: 'markdown',
        },
      },
    ],
    edges: [
      {
        id: 'edge-start-planner',
        source: 'node-start',
        target: 'node-planner',
        type: 'workflowEdge',
      },
      {
        id: 'edge-planner-condition',
        source: 'node-planner',
        target: 'node-condition',
        type: 'workflowEdge',
      },
      {
        id: 'edge-condition-frontend',
        source: 'node-condition',
        sourceHandle: 'true',
        target: 'node-frontend',
        type: 'workflowEdge',
        data: { label: '并行' },
      },
      {
        id: 'edge-condition-backend',
        source: 'node-condition',
        sourceHandle: 'false',
        target: 'node-backend',
        type: 'workflowEdge',
        data: { label: '同步后端' },
      },
      {
        id: 'edge-frontend-output',
        source: 'node-frontend',
        target: 'node-output',
        type: 'workflowEdge',
      },
      {
        id: 'edge-backend-output',
        source: 'node-backend',
        target: 'node-output',
        type: 'workflowEdge',
      },
    ],
  }
}

function cloneSnapshot(doc: WorkflowDocument): HistorySnapshot {
  return {
    nodes: structuredClone(doc.nodes),
    edges: structuredClone(doc.edges),
  }
}

const sessions = new Map<string, WorkflowWsAdapter>()
const creating = new Map<string, Promise<WorkflowDocument>>()
let mounted: string | undefined
let hydration: Promise<void> | undefined

function publishSyncError(error: unknown) {
  useWorkflowStore.setState({ syncError: error instanceof Error ? error.message : String(error) })
}

function workflowSession(document: WorkflowDocument) {
  const existing = sessions.get(document.id)
  if (existing) return existing
  const adapter = new WorkflowWsAdapter({
    workflow: document,
    created: creating.get(document.id),
    onGraph(workflow) {
      useWorkflowStore.setState((state) => ({ workflows: { ...state.workflows, [workflow.id]: workflow } }))
    },
    onState(syncState) {
      if (mounted === document.id) useWorkflowStore.setState({ syncState })
    },
    onError(syncError, syncConflict) {
      if (mounted === document.id) useWorkflowStore.setState({ syncError, syncConflict })
    },
    onSnapshot(runtime) {
      if (mounted !== document.id) return
      const logs = Object.fromEntries(Object.entries(runtime.logs).map(([node, messages]) => [
        node, messages.flatMap((message) => message.parts.map((part) => part.content ?? '')).join('').slice(-24_000),
      ]))
      useWorkflowStore.setState({ runtime, logs })
    },
    onNotice(events) {
      if (mounted !== document.id) return
      useWorkflowStore.setState((state) => ({ logs: events.reduce((logs, event) =>
        state.runtime?.activeRun?.runId === event.runId ? appendWorkflowLogs(logs, event) : logs, state.logs) }))
    },
  })
  sessions.set(document.id, adapter)
  return adapter
}

function saveToServer(workflows: Record<string, WorkflowDocument>, activeWorkflowId: string) {
  if (typeof window === 'undefined') return
  try { window.sessionStorage.setItem('agenthub:active-workflow', activeWorkflowId) } catch {}
  const previous = useWorkflowStore.getState().workflows
  for (const [id, document] of Object.entries(workflows)) {
    if (!previous[id]) {
      const promise = createRemote(document)
      creating.set(id, promise)
      void promise.catch(publishSyncError).finally(() => creating.delete(id))
    } else if (previous[id] !== document) {
      workflowSession(previous[id]).edit(previous[id], document)
    }
  }
}

function computeLayeredLayout(nodes: WorkflowNode[], edges: WorkflowEdge[]): WorkflowNode[] {
  if (nodes.length === 0) return nodes

  const inDegree = new Map<string, number>()
  const adj = new Map<string, string[]>()
  for (const node of nodes) {
    inDegree.set(node.id, 0)
    adj.set(node.id, [])
  }
  for (const edge of edges) {
    if (!inDegree.has(edge.source) || !inDegree.has(edge.target)) continue
    adj.get(edge.source)?.push(edge.target)
    inDegree.set(edge.target, (inDegree.get(edge.target) ?? 0) + 1)
  }

  const level = new Map<string, number>()
  const queue: string[] = []
  for (const [id, deg] of inDegree.entries()) {
    if (deg === 0) {
      level.set(id, 0)
      queue.push(id)
    }
  }

  while (queue.length > 0) {
    const current = queue.shift()
    if (!current) break
    const curLevel = level.get(current) ?? 0
    for (const next of adj.get(current) ?? []) {
      const nextLevel = Math.max(level.get(next) ?? 0, curLevel + 1)
      level.set(next, nextLevel)
      const remaining = (inDegree.get(next) ?? 1) - 1
      inDegree.set(next, remaining)
      if (remaining === 0) queue.push(next)
    }
  }

  for (const node of nodes) {
    if (!level.has(node.id)) level.set(node.id, 0)
  }

  const columns = new Map<number, WorkflowNode[]>()
  for (const node of nodes) {
    const col = level.get(node.id) ?? 0
    const bucket = columns.get(col) ?? []
    bucket.push(node)
    columns.set(col, bucket)
  }

  const COL_GAP = 338
  const ROW_GAP = 208
  const START_X = 52
  const CENTER_Y = 234

  const nextPos = new Map<string, { x: number; y: number }>()
  for (const [col, bucket] of columns.entries()) {
    const totalHeight = (bucket.length - 1) * ROW_GAP
    const startY = CENTER_Y - totalHeight / 2
    bucket.forEach((node, index) => {
      nextPos.set(node.id, {
        x: Math.round((START_X + col * COL_GAP) / 26) * 26,
        y: Math.round((startY + index * ROW_GAP) / 26) * 26,
      })
    })
  }

  return nodes.map((node) => ({
    ...node,
    position: nextPos.get(node.id) ?? node.position,
  }))
}

interface WorkflowStoreState {
  hydrated: boolean
  runtime: WorkflowSnapshot | null
  logs: Record<string, string>
  syncState: WebSocketState
  syncError: string | null
  syncConflict: boolean
  workflows: Record<string, WorkflowDocument>
  activeWorkflowId: string
  selectedNodeId: string | null
  tool: CanvasTool
  snapEnabled: boolean
  miniMapOpen: boolean
  shortcutHelpOpen: boolean
  past: HistorySnapshot[]
  future: HistorySnapshot[]

  hydrate(): void
  connectWorkflow(id: string): () => void
  workflowCommand(method: string, data: Record<string, unknown>): Promise<unknown>
  resolveConflict(keepEdits: boolean): Promise<void>
  selectRun(runId: string): void
  setActiveWorkflow(id: string): void
  createWorkflow(name?: string): string
  duplicateWorkflow(id: string): string | null
  deleteWorkflow(id: string): void
  renameWorkflow(id: string, name: string): void
  resetActiveWorkflowToTemplate(): void
  exportActiveWorkflowJson(): string
  importWorkflowJson(raw: string): { ok: true; id: string } | { ok: false; error: string }

  onNodesChange(changes: NodeChangeset<WorkflowNode>): void
  onEdgesChange(changes: EdgeChangeset<WorkflowEdge>): void
  onConnect(connection: Connection): void
  addNode(kind: WorkflowNodeKind, position?: { x: number; y: number }): string
  duplicateNode(nodeId: string): string | null
  deleteNode(nodeId: string): void
  deleteEdge(edgeId: string): void
  updateNodeData(nodeId: string, patch: Partial<WorkflowNodeData>): void
  autoLayoutActiveWorkflow(): void

  pushHistory(): void
  undo(): void
  redo(): void

  setSelectedNodeId(id: string | null): void
  setTool(tool: CanvasTool): void
  toggleSnap(): void
  toggleMiniMap(): void
  setShortcutHelpOpen(open: boolean): void
}

const initialWorkflow = createTemplateWorkflow()

export const useWorkflowStore = create<WorkflowStoreState>((set, get) => ({
  hydrated: false,
  runtime: null,
  logs: {},
  syncState: 'disconnected',
  syncError: null,
  syncConflict: false,
  workflows: { [initialWorkflow.id]: initialWorkflow },
  activeWorkflowId: initialWorkflow.id,
  selectedNodeId: null,
  tool: 'move',
  snapEnabled: true,
  miniMapOpen: false,
  shortcutHelpOpen: false,
  past: [],
  future: [],

  hydrate: () => {
    if (get().hydrated || hydration || typeof window === 'undefined') return
    hydration = (async () => {
      const remote = await listWorkflows()
      let local: ReturnType<typeof persistedStoreSchema.parse> | undefined
      try {
        const raw = window.localStorage.getItem(STORAGE_KEY)
        if (raw) local = persistedStoreSchema.parse(JSON.parse(raw))
      } catch {
        // Keep unrecognized legacy data available for manual recovery.
      }
      if (local) {
        for (const draft of Object.values(local.workflows)) {
          if (remote.some((document) => document.id === draft.id)) {
            const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(draft)))
            const key = Array.from(new Uint8Array(hash).slice(0, 12), (byte) => byte.toString(16).padStart(2, '0')).join('')
            const importedId = `wf-import-${key}`
            if (!remote.some((document) => document.id === importedId)) {
              remote.push(await createRemote({ ...draft, id: importedId, name: `${draft.name}（已导入）` }))
            }
            if (local.activeWorkflowId === draft.id) local.activeWorkflowId = importedId
          } else remote.push(await createRemote(draft))
        }
        window.localStorage.removeItem(STORAGE_KEY)
      }
      if (!remote.length) remote.push(await createRemote(createTemplateWorkflow()))
      const workflows = Object.fromEntries(remote.map((document) => [document.id, document]))
      let chosen = local?.activeWorkflowId
      try { chosen = window.sessionStorage.getItem('agenthub:active-workflow') ?? chosen } catch {}
      set({ hydrated: true, workflows, activeWorkflowId: chosen && workflows[chosen] ? chosen : remote[0].id,
        selectedNodeId: null, past: [], future: [], syncError: null })
    })().catch(publishSyncError).finally(() => { hydration = undefined })
  },

  connectWorkflow: (id) => {
    const workflow = get().workflows[id]
    if (!workflow) return () => {}
    mounted = id
    set({ runtime: null, logs: {}, syncError: null, syncConflict: false })
    const adapter = workflowSession(workflow)
    adapter.connect()
    return () => {
      adapter.disconnect()
      if (mounted === id) mounted = undefined
    }
  },

  workflowCommand: (method, data) => {
    const adapter = sessions.get(get().activeWorkflowId)
    if (!adapter) return Promise.reject(new Error('工作流连接尚未就绪'))
    return adapter.command(method, data)
  },

  resolveConflict: async (keepEdits) => {
    await sessions.get(get().activeWorkflowId)?.resolveConflict(keepEdits)
  },

  selectRun: (runId) => sessions.get(get().activeWorkflowId)?.selectRun(runId),

  setActiveWorkflow: (id) => {
    const state = get()
    if (!state.workflows[id] || state.activeWorkflowId === id) return
    saveToServer(state.workflows, id)
    set({
      activeWorkflowId: id,
      selectedNodeId: null,
      past: [],
      future: [],
    })
  },

  createWorkflow: (name) => {
    const state = get()
    const id = `wf-${nanoid(8)}`
    const count = Object.keys(state.workflows).length + 1
    const doc: WorkflowDocument = {
      id,
      name: name?.trim() || `未命名工作流 ${count}`,
      description: '空白编排画布',
      updatedAt: Date.now(),
      nodes: [
        {
          id: `node-${nanoid(6)}`,
          type: 'workflowNode',
          position: { x: 130, y: 208 },
          data: createDefaultNodeData('start'),
        },
      ],
      edges: [],
    }
    const nextWorkflows = { ...state.workflows, [id]: doc }
    saveToServer(nextWorkflows, id)
    set({
      workflows: nextWorkflows,
      activeWorkflowId: id,
      selectedNodeId: null,
      past: [],
      future: [],
    })
    return id
  },

  duplicateWorkflow: (id) => {
    const state = get()
    const source = state.workflows[id]
    if (!source) return null
    const nextId = `wf-${nanoid(8)}`
    const copy: WorkflowDocument = {
      ...structuredClone(source),
      id: nextId,
      name: `${source.name} 副本`,
      revision: 0,
      updatedAt: Date.now(),
    }
    const nextWorkflows = { ...state.workflows, [nextId]: copy }
    saveToServer(nextWorkflows, nextId)
    set({
      workflows: nextWorkflows,
      activeWorkflowId: nextId,
      selectedNodeId: null,
      past: [],
      future: [],
    })
    return nextId
  },

  deleteWorkflow: (id) => {
    const remove = async () => {
      if (typeof window !== 'undefined') {
        await creating.get(id)
        await deleteRemote(id)
      }
      const state = get()
      if (!state.workflows[id]) return
      sessions.get(id)?.disconnect()
      sessions.delete(id)
      const entries = Object.entries(state.workflows).filter(([key]) => key !== id)
      if (!entries.length) {
        const fresh = createTemplateWorkflow(`wf-${nanoid(8)}`)
        entries.push([fresh.id, fresh])
      }
      const activeWorkflowId = state.activeWorkflowId === id ? entries[0][0] : state.activeWorkflowId
      const workflows = Object.fromEntries(entries)
      saveToServer(workflows, activeWorkflowId)
      set({ workflows, activeWorkflowId, selectedNodeId: null, past: [], future: [] })
    }
    void remove().catch(publishSyncError)
  },

  renameWorkflow: (id, name) => {
    const trimmed = name.trim()
    if (!trimmed) return
    const state = get()
    const target = state.workflows[id]
    if (!target || target.name === trimmed) return
    const nextWorkflows = {
      ...state.workflows,
      [id]: { ...target, name: trimmed, updatedAt: Date.now() },
    }
    saveToServer(nextWorkflows, state.activeWorkflowId)
    set({ workflows: nextWorkflows })
  },

  resetActiveWorkflowToTemplate: () => {
    const state = get()
    const current = state.workflows[state.activeWorkflowId]
    if (!current) return
    const snapshot = cloneSnapshot(current)
    const template = createTemplateWorkflow(current.id)
    const nextDoc: WorkflowDocument = {
      ...template,
      name: current.name,
      revision: current.revision,
      updatedAt: Date.now(),
    }
    const nextWorkflows = { ...state.workflows, [current.id]: nextDoc }
    saveToServer(nextWorkflows, state.activeWorkflowId)
    set({
      workflows: nextWorkflows,
      selectedNodeId: null,
      past: [...state.past.slice(-(MAX_HISTORY - 1)), snapshot],
      future: [],
    })
  },

  exportActiveWorkflowJson: () => {
    const state = get()
    const current = state.workflows[state.activeWorkflowId]
    if (!current) return '{}'
    return JSON.stringify(current, null, 2)
  },

  importWorkflowJson: (raw) => {
    try {
      const parsed = workflowDocumentSchema.safeParse(JSON.parse(raw))
      if (!parsed.success) {
        return { ok: false, error: '工作流 JSON 格式不符合规范' }
      }
      const state = get()
      const id = `wf-${nanoid(8)}`
      const imported: WorkflowDocument = {
        ...(parsed.data as WorkflowDocument),
        id,
        revision: 0,
        updatedAt: Date.now(),
      }
      const nextWorkflows = { ...state.workflows, [id]: imported }
      saveToServer(nextWorkflows, id)
      set({
        workflows: nextWorkflows,
        activeWorkflowId: id,
        selectedNodeId: null,
        past: [],
        future: [],
      })
      return { ok: true, id }
    } catch {
      return { ok: false, error: '无法解析 JSON 文件' }
    }
  },

  pushHistory: () => {
    const state = get()
    const current = state.workflows[state.activeWorkflowId]
    if (!current) return
    set({
      past: [...state.past.slice(-(MAX_HISTORY - 1)), cloneSnapshot(current)],
      future: [],
    })
  },

  undo: () => {
    const state = get()
    const current = state.workflows[state.activeWorkflowId]
    if (!current || state.past.length === 0) return
    const previous = state.past[state.past.length - 1]
    const nextDoc: WorkflowDocument = {
      ...current,
      nodes: previous.nodes,
      edges: previous.edges,
      updatedAt: Date.now(),
    }
    const nextWorkflows = { ...state.workflows, [current.id]: nextDoc }
    saveToServer(nextWorkflows, state.activeWorkflowId)
    set({
      workflows: nextWorkflows,
      past: state.past.slice(0, -1),
      future: [cloneSnapshot(current), ...state.future.slice(0, MAX_HISTORY - 1)],
      selectedNodeId: null,
    })
  },

  redo: () => {
    const state = get()
    const current = state.workflows[state.activeWorkflowId]
    if (!current || state.future.length === 0) return
    const next = state.future[0]
    const nextDoc: WorkflowDocument = {
      ...current,
      nodes: next.nodes,
      edges: next.edges,
      updatedAt: Date.now(),
    }
    const nextWorkflows = { ...state.workflows, [current.id]: nextDoc }
    saveToServer(nextWorkflows, state.activeWorkflowId)
    set({
      workflows: nextWorkflows,
      past: [...state.past.slice(-(MAX_HISTORY - 1)), cloneSnapshot(current)],
      future: state.future.slice(1),
      selectedNodeId: null,
    })
  },

  onNodesChange: (changes) => {
    const state = get()
    const current = state.workflows[state.activeWorkflowId]
    if (!current) return
    const list = changes.toArray()
    const shouldRecordHistory = changes.getByType('remove').length > 0
    const nextNodes = changes.applyTo(current.nodes)
    const nextDoc: WorkflowDocument = {
      ...current,
      nodes: nextNodes,
      updatedAt: Date.now(),
    }
    const nextWorkflows = { ...state.workflows, [current.id]: nextDoc }
    const shouldPersist = list.some((c) => c.type !== 'select' && c.type !== 'dimensions')
    if (shouldPersist) {
      saveToServer(nextWorkflows, state.activeWorkflowId)
    }
    const removedSelected =
      state.selectedNodeId !== null && !nextNodes.some((n) => n.id === state.selectedNodeId)
    set({
      workflows: nextWorkflows,
      selectedNodeId: removedSelected ? null : state.selectedNodeId,
      past: shouldRecordHistory
        ? [...state.past.slice(-(MAX_HISTORY - 1)), cloneSnapshot(current)]
        : state.past,
      future: shouldRecordHistory ? [] : state.future,
    })
  },

  onEdgesChange: (changes) => {
    const state = get()
    const current = state.workflows[state.activeWorkflowId]
    if (!current) return
    const list = changes.toArray()
    const shouldRecordHistory = changes.getByType('remove').length > 0
    const nextEdges = changes.applyTo(current.edges)
    const nextDoc: WorkflowDocument = {
      ...current,
      edges: nextEdges,
      updatedAt: Date.now(),
    }
    const nextWorkflows = { ...state.workflows, [current.id]: nextDoc }
    if (list.some((c) => c.type !== 'select')) {
      saveToServer(nextWorkflows, state.activeWorkflowId)
    }
    set({
      workflows: nextWorkflows,
      past: shouldRecordHistory
        ? [...state.past.slice(-(MAX_HISTORY - 1)), cloneSnapshot(current)]
        : state.past,
      future: shouldRecordHistory ? [] : state.future,
    })
  },

  onConnect: (connection) => {
    const state = get()
    const current = state.workflows[state.activeWorkflowId]
    if (!current || !connection.source || !connection.target) return
    if (connection.source === connection.target) return
    const duplicate = current.edges.some(
      (edge) =>
        edge.source === connection.source &&
        edge.target === connection.target &&
        (edge.sourceHandle ?? null) === (connection.sourceHandle ?? null),
    )
    if (duplicate) return

    const snapshot = cloneSnapshot(current)
    const label =
      connection.sourceHandle === 'true'
        ? '满足'
        : connection.sourceHandle === 'false'
          ? '否则'
          : connection.sourceHandle === 'repeat'
            ? '继续迭代'
            : connection.sourceHandle === 'exit'
              ? '退出闭环'
              : connection.sourceHandle === 'approve'
                ? '批准'
                : connection.sourceHandle === 'reject'
                  ? '拒绝'
                  : connection.sourceHandle || undefined
    const nextEdges = addEdge(
      {
        ...connection,
        id: `edge-${nanoid(8)}`,
        type: 'workflowEdge',
        data: label ? { label } : undefined,
      },
      current.edges,
    )
    const nextDoc: WorkflowDocument = {
      ...current,
      edges: nextEdges,
      updatedAt: Date.now(),
    }
    const nextWorkflows = { ...state.workflows, [current.id]: nextDoc }
    saveToServer(nextWorkflows, state.activeWorkflowId)
    set({
      workflows: nextWorkflows,
      past: [...state.past.slice(-(MAX_HISTORY - 1)), snapshot],
      future: [],
    })
  },

  addNode: (kind, position) => {
    const state = get()
    const current = state.workflows[state.activeWorkflowId]
    if (!current) return ''
    const snapshot = cloneSnapshot(current)
    const id = `node-${nanoid(6)}`
    const fallbackX = 260 + (current.nodes.length % 4) * 78
    const fallbackY = 156 + (current.nodes.length % 4) * 52
    const nextNode: WorkflowNode = {
      id,
      type: 'workflowNode',
      position: position ?? { x: fallbackX, y: fallbackY },
      data: createDefaultNodeData(kind),
    }
    const nextDoc: WorkflowDocument = {
      ...current,
      nodes: [...current.nodes, nextNode],
      updatedAt: Date.now(),
    }
    const nextWorkflows = { ...state.workflows, [current.id]: nextDoc }
    saveToServer(nextWorkflows, state.activeWorkflowId)
    set({
      workflows: nextWorkflows,
      selectedNodeId: id,
      past: [...state.past.slice(-(MAX_HISTORY - 1)), snapshot],
      future: [],
    })
    return id
  },

  duplicateNode: (nodeId) => {
    const state = get()
    const current = state.workflows[state.activeWorkflowId]
    const target = current?.nodes.find((n) => n.id === nodeId)
    if (!current || !target) return null
    const snapshot = cloneSnapshot(current)
    const nextId = `node-${nanoid(6)}`
    const copy: WorkflowNode = {
      ...structuredClone(target),
      id: nextId,
      selected: false,
      position: {
        x: target.position.x + 52,
        y: target.position.y + 52,
      },
      data: {
        ...structuredClone(target.data),
        title: `${target.data.title} 副本`,
      },
    }
    const nextDoc: WorkflowDocument = {
      ...current,
      nodes: [...current.nodes, copy],
      updatedAt: Date.now(),
    }
    const nextWorkflows = { ...state.workflows, [current.id]: nextDoc }
    saveToServer(nextWorkflows, state.activeWorkflowId)
    set({
      workflows: nextWorkflows,
      selectedNodeId: nextId,
      past: [...state.past.slice(-(MAX_HISTORY - 1)), snapshot],
      future: [],
    })
    return nextId
  },

  deleteNode: (nodeId) => {
    const state = get()
    const current = state.workflows[state.activeWorkflowId]
    if (!current || !current.nodes.some((n) => n.id === nodeId)) return
    const snapshot = cloneSnapshot(current)
    const nextDoc: WorkflowDocument = {
      ...current,
      nodes: current.nodes.filter((n) => n.id !== nodeId),
      edges: current.edges.filter((e) => e.source !== nodeId && e.target !== nodeId),
      updatedAt: Date.now(),
    }
    const nextWorkflows = { ...state.workflows, [current.id]: nextDoc }
    saveToServer(nextWorkflows, state.activeWorkflowId)
    set({
      workflows: nextWorkflows,
      selectedNodeId: state.selectedNodeId === nodeId ? null : state.selectedNodeId,
      past: [...state.past.slice(-(MAX_HISTORY - 1)), snapshot],
      future: [],
    })
  },

  deleteEdge: (edgeId) => {
    const state = get()
    const current = state.workflows[state.activeWorkflowId]
    if (!current || !current.edges.some((e) => e.id === edgeId)) return
    const snapshot = cloneSnapshot(current)
    const nextDoc: WorkflowDocument = {
      ...current,
      edges: current.edges.filter((e) => e.id !== edgeId),
      updatedAt: Date.now(),
    }
    const nextWorkflows = { ...state.workflows, [current.id]: nextDoc }
    saveToServer(nextWorkflows, state.activeWorkflowId)
    set({
      workflows: nextWorkflows,
      past: [...state.past.slice(-(MAX_HISTORY - 1)), snapshot],
      future: [],
    })
  },

  updateNodeData: (nodeId, patch) => {
    const state = get()
    const current = state.workflows[state.activeWorkflowId]
    if (!current) return
    const nextNodes = current.nodes.map((node) =>
      node.id === nodeId ? { ...node, data: { ...node.data, ...patch } } : node,
    )
    const nextDoc: WorkflowDocument = {
      ...current,
      nodes: nextNodes,
      updatedAt: Date.now(),
    }
    const nextWorkflows = { ...state.workflows, [current.id]: nextDoc }
    saveToServer(nextWorkflows, state.activeWorkflowId)
    set({ workflows: nextWorkflows })
  },

  autoLayoutActiveWorkflow: () => {
    const state = get()
    const current = state.workflows[state.activeWorkflowId]
    if (!current) return
    const snapshot = cloneSnapshot(current)
    const nextNodes = computeLayeredLayout(current.nodes, current.edges)
    const nextDoc: WorkflowDocument = {
      ...current,
      nodes: nextNodes,
      updatedAt: Date.now(),
    }
    const nextWorkflows = { ...state.workflows, [current.id]: nextDoc }
    saveToServer(nextWorkflows, state.activeWorkflowId)
    set({
      workflows: nextWorkflows,
      past: [...state.past.slice(-(MAX_HISTORY - 1)), snapshot],
      future: [],
    })
  },

  setSelectedNodeId: (id) => set({ selectedNodeId: id }),
  setTool: (tool) => set({ tool }),
  toggleSnap: () => set((s) => ({ snapEnabled: !s.snapEnabled })),
  toggleMiniMap: () => set((s) => ({ miniMapOpen: !s.miniMapOpen })),
  setShortcutHelpOpen: (open) => set({ shortcutHelpOpen: open }),
}))
