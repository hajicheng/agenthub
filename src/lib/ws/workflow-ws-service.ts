import { nanoid } from 'nanoid'
import { z } from 'zod'

import { workflowDocumentSchema, workflowEdgeSchema, workflowNodeSchema, type WorkflowDocument } from '@/lib/workflow-model'
import { parseEventId } from '@/lib/stream-resync'
import type { StreamEvent } from '@/shared/types'
import { WebSocketClient, WebSocketRequestError, type WebSocketState } from './websocket-client'

const statsSchema = z.object({ durationMs: z.number(), usage: z.record(z.string(), z.number()),
nodes: z.record(z.string(), z.object({ durationMs: z.number(), usage: z.record(z.string(), z.number()) })).optional() })
const runSchema = z.object({ runId: z.string(), conversationId: z.string().nullable(), status: z.string(), error: z.string().nullable(),
  stats: statsSchema.optional() })
const nodeRunSchema = z.object({ node_id: z.string(), id: z.string(), status: z.string(), attempt: z.number(),
  agent_run_id: z.string().nullable(), output_json: z.string().nullable(), error: z.string().nullable() })
const approvalSchema = z.looseObject({ id: z.string(), runId: z.string(), toolName: z.string().optional(),
  kind: z.string().optional(), title: z.string().optional(), gateMode: z.string().optional(),
  prompt: z.string().optional(), contextPreview: z.string().optional(), multiSelect: z.boolean().optional(),
  questions: z.array(z.object({ question: z.string(), multiSelect: z.boolean().optional(), options: z.array(z.object({ label: z.string() })) })).optional() })
const logPartSchema = z.looseObject({ type: z.string(), content: z.string().optional(), toolName: z.string().optional() })
const messagesSchema = z.record(z.string(), z.array(z.object({ parts: z.array(logPartSchema) })))
const providerProbeSchema = z.object({
  status: z.string().optional(),
  statusMessage: z.string().nullish(),
  models: z.array(z.object({
    id: z.string(), name: z.string(), isDefault: z.boolean().optional(),
    effortLevels: z.array(z.string()).optional(), defaultReasoningEffort: z.string().nullish(),
  })).default([]),
  effortLevels: z.array(z.string()).optional(),
  configOptions: z.array(z.record(z.string(), z.unknown())).optional(),
})
const availableAgentSchema = z.object({
  id: z.string(), name: z.string(), avatar: z.string().nullish(), modelId: z.string().nullish(),
  isBuiltin: z.boolean().optional(), providerInstanceId: z.string().nullish(), adapterName: z.string().optional(),
  providerOptions: z.record(z.string(), z.unknown()).default({}),
})
const externalAgentSchema = z.object({
  agentId: z.string().nullable(), providerInstanceId: z.string().nullable(), driverKind: z.string(),
  name: z.string(), displayName: z.string(), accentColor: z.string().nullish(), acpAgentId: z.string().nullish(),
  avatar: z.string().nullish(), modelId: z.string().nullish(), providerOptions: z.record(z.string(), z.unknown()).default({}),
  snapshot: providerProbeSchema.nullable(),
})
const snapshotSchema = z.object({ workflow: workflowDocumentSchema, revision: z.number(), eventId: z.string(), activeRun: runSchema.nullable(),
  runs: z.array(runSchema), nodeRuns: z.array(nodeRunSchema), approvals: z.array(approvalSchema), logs: messagesSchema,
  availableAgents: z.array(availableAgentSchema),
  providerSnapshots: z.array(z.object({
    id: z.string(), driverKind: z.string().optional(), displayName: z.string().optional(),
    accentColor: z.string().nullish(), enabled: z.boolean().optional(), snapshot: providerProbeSchema.nullable(),
  })).default([]),
  externalCatalog: z.array(externalAgentSchema).default([]),
  defaultWorkflowId: z.string().nullable().optional(),
})
const noticeSchema = z.looseObject({ kind: z.string(), nodeId: z.string(), runId: z.string(), payload: z.unknown(), eventId: z.string().optional() })
const frameBatchSchema = z.object({ kind: z.literal('batch'), payload: z.array(noticeSchema) })
const deltaSchema = z.looseObject({ chunk: z.string().optional(), delta: z.object({ text: z.string() }).optional() })

export type WorkflowExternalAgent = z.infer<typeof externalAgentSchema>
export type WorkflowAvailableAgent = z.infer<typeof availableAgentSchema>
export type WorkflowProviderProbe = z.infer<typeof providerProbeSchema>
export type WorkflowSnapshot = z.infer<typeof snapshotSchema>
export type WorkflowRun = z.infer<typeof runSchema>
export type WorkflowRunStats = z.infer<typeof statsSchema>
export type WorkflowNotice = z.infer<typeof noticeSchema>

type CanvasOp =
  | { kind: 'node.upsert'; id: string; node: z.infer<typeof workflowNodeSchema> }
  | { kind: 'edge.upsert'; id: string; edge: z.infer<typeof workflowEdgeSchema> }
  | { kind: 'node.delete' | 'edge.delete'; id: string }

interface Batch {
  clientOpId: string
  baseRevision: number
  ops: CanvasOp[]
}

const path = (workflowId: string) => `/api/workflows/${encodeURIComponent(workflowId)}`

export async function workflowRequest(url: string, init?: RequestInit): Promise<unknown> {
  const response = await fetch(url, { ...init, headers: { 'Content-Type': 'application/json', ...init?.headers }, cache: 'no-store' })
  if (response.status === 204) return null
  const body: unknown = await response.json()
  if (!response.ok) {
    const error = z.object({ detail: z.string() }).safeParse(body)
    throw new Error(error.success ? error.data.detail : `工作流请求失败 (${response.status})`)
  }
  return body
}

export async function listWorkflows(): Promise<WorkflowDocument[]> {
  return z.object({ workflows: z.array(workflowDocumentSchema) }).parse(await workflowRequest('/api/workflows')).workflows
}

export async function fetchActiveWorkflowRuns(): Promise<StreamEvent[]> {
  const run = runSchema.extend({ workflowId: z.string(), conversationId: z.string(), updatedAt: z.number() })
  const data = z.object({ runs: z.array(run) }).parse(await workflowRequest('/api/workflows/active-runs'))
  return data.runs.map((item) => ({ ...item, type: 'workflow.run.updated', timestamp: item.updatedAt }))
}

export async function createWorkflow(document: WorkflowDocument): Promise<WorkflowDocument> {
  const data = await workflowRequest('/api/workflows', { method: 'POST', body: JSON.stringify(workflowDocumentSchema.parse(document)) })
  return z.object({ workflow: workflowDocumentSchema }).parse(data).workflow
}

const providersSchema = z.object({
  instances: z.array(z.object({ id: z.string(), driverKind: z.string(), displayName: z.string(), enabled: z.boolean(),
    accentColor: z.string().nullish(), hasApiKey: z.boolean().optional(),
    config: z.looseObject({ homeMode: z.enum(['isolated', 'inherit_user']).optional() }).optional(),
    lastSnapshot: providerProbeSchema.nullable() })),
  externalCatalog: z.array(externalAgentSchema),
  detectedDrivers: z.array(z.object({
    driverKind: z.string(), displayName: z.string(), binaryPath: z.string(),
  })).default([]),
})

type WorkflowProvidersResult = z.infer<typeof providersSchema>
const inFlightProviders = new Map<boolean, Promise<WorkflowProvidersResult>>()

export function fetchWorkflowProviders(options?: { includeDetected?: boolean }): Promise<WorkflowProvidersResult> {
  const includeDetected = options?.includeDetected ?? false
  const existing = inFlightProviders.get(includeDetected)
  if (existing) return existing
  const headers = includeDetected ? undefined : { 'X-Skip-Driver-Detect': '1' }
  const promise = workflowRequest('/api/providers', headers ? { headers } : undefined)
    .then((data) => providersSchema.parse(data))
    .finally(() => {
      if (inFlightProviders.get(includeDetected) === promise) inFlightProviders.delete(includeDetected)
    })
  inFlightProviders.set(includeDetected, promise)
  return promise
}

let cachedBackendPort: number | null = null
let inFlightBackendPort: Promise<number> | null = null

async function resolveBackendPort(signal: AbortSignal): Promise<number> {
  if (cachedBackendPort !== null) return cachedBackendPort
  if (signal.aborted) throw new DOMException('Aborted', 'AbortError')
  if (!inFlightBackendPort) {
    const req = fetch('/api/health', { cache: 'no-store' })
      .then((res) => res.json())
      .then((data) => {
        const { backendPort } = z.object({ backendPort: z.number().int().min(1).max(65535) }).parse(data)
        cachedBackendPort = backendPort
        return backendPort
      })
      .finally(() => {
        if (inFlightBackendPort === req) inFlightBackendPort = null
      })
    req.catch(() => {})
    inFlightBackendPort = req
  }
  const pending = inFlightBackendPort
  return await new Promise<number>((resolve, reject) => {
    const onAbort = () => reject(new DOMException('Aborted', 'AbortError'))
    signal.addEventListener('abort', onAbort, { once: true })
    pending.then(
      (port) => {
        signal.removeEventListener('abort', onAbort)
        resolve(port)
      },
      (err) => {
        signal.removeEventListener('abort', onAbort)
        reject(err)
      },
    )
  })
}

export async function ensureWorkflowAgent(instanceId: string): Promise<WorkflowAvailableAgent> {
  const data = await workflowRequest(`/api/providers/${encodeURIComponent(instanceId)}/ensure-agent`, { method: 'POST' })
  return z.object({ agent: availableAgentSchema }).parse(data).agent
}

export async function probeWorkflowProvider(instanceId: string): Promise<WorkflowProviderProbe> {
  const data = await workflowRequest(`/api/providers/instances/${encodeURIComponent(instanceId)}/probe`, { method: 'POST' })
  return z.object({ snapshot: providerProbeSchema }).parse(data).snapshot
}

export async function setWorkflowDefault(id: string | null): Promise<string | null> {
  const data = await workflowRequest(id === null ? '/api/workflows/default' : `${path(id)}/default`,
    { method: id === null ? 'DELETE' : 'PUT' })
  return z.object({ defaultWorkflowId: z.string().nullable() }).parse(data).defaultWorkflowId
}

export async function duplicateWorkflow(id: string, name: string, bindConversationId?: string): Promise<WorkflowDocument> {
  const data = await workflowRequest(`${path(id)}/duplicate`, {
    method: 'POST', body: JSON.stringify({ name, bindConversationId }),
  })
  return z.object({ workflow: workflowDocumentSchema }).parse(data).workflow
}

export function deleteWorkflow(id: string) {
  return workflowRequest(path(id), { method: 'DELETE' })
}

export async function controlWorkflowRun(runId: string, action: 'cancel') {
  await workflowRequest(`/api/workflows/runs/${encodeURIComponent(runId)}/control`, {
    method: 'POST', body: JSON.stringify({ action }),
  })
}

export async function launchConversationWorkflow(id: string, conversationId: string, text: string) {
  return workflowRequest(`${path(id)}/runs`, { method: 'POST', body: JSON.stringify({ idempotencyKey: nanoid(), conversationId, input: { text } }) })
}

export async function issueWebhookToken(id: string, rotate = false): Promise<string> {
  const data = await workflowRequest(`${path(id)}/webhook-token`, { method: 'POST', body: JSON.stringify({ rotate }) })
  return z.object({ webhookToken: z.string() }).parse(data).webhookToken
}

export async function revokeWebhookToken(id: string): Promise<void> {
  await workflowRequest(`${path(id)}/webhook-token`, { method: 'DELETE' })
}

function elementChanges(before: WorkflowDocument, after: WorkflowDocument): CanvasOp[] {
  const old = workflowDocumentSchema.parse(before)
  const next = workflowDocumentSchema.parse(after)
  const ops: CanvasOp[] = []
  for (const node of old.nodes) if (!next.nodes.some((item) => item.id === node.id)) ops.push({ kind: 'node.delete', id: node.id })
  for (const edge of old.edges) if (!next.edges.some((item) => item.id === edge.id)) ops.push({ kind: 'edge.delete', id: edge.id })
  for (const node of next.nodes) if (JSON.stringify(old.nodes.find((item) => item.id === node.id)) !== JSON.stringify(node)) {
    ops.push({ kind: 'node.upsert', id: node.id, node })
  }
  for (const edge of next.edges) if (JSON.stringify(old.edges.find((item) => item.id === edge.id)) !== JSON.stringify(edge)) {
    ops.push({ kind: 'edge.upsert', id: edge.id, edge })
  }
  return ops
}

function mergeOps(ops: CanvasOp[]): CanvasOp[] {
  const latest = new Map<string, CanvasOp>()
  for (const op of ops) {
    if (op.kind === 'node.delete') {
      for (const [key, entry] of latest) {
        if (entry.kind === 'edge.upsert' && (entry.edge.source === op.id || entry.edge.target === op.id)) latest.delete(key)
      }
    }
    const key = `${op.kind.split('.')[0]}:${op.id}`
    latest.delete(key)
    latest.set(key, op)
  }
  const values = [...latest.values()]
  return [...values.filter((op) => op.kind.startsWith('node')), ...values.filter((op) => op.kind.startsWith('edge'))]
}

function applyOps(document: WorkflowDocument, ops: CanvasOp[]): WorkflowDocument {
  const nodes = new Map(document.nodes.map((node) => [node.id, node]))
  const edges = new Map(document.edges.map((edge) => [edge.id, edge]))
  for (const op of ops) {
    if (op.kind === 'node.upsert') nodes.set(op.id, op.node)
    else if (op.kind === 'edge.upsert') edges.set(op.id, op.edge)
    else if (op.kind === 'node.delete') nodes.delete(op.id)
    else edges.delete(op.id)
  }
  return { ...document, nodes: [...nodes.values()], edges: [...edges.values()].filter((edge) => nodes.has(edge.source) && nodes.has(edge.target)) }
}

export function workflowLogPart(part: z.infer<typeof logPartSchema>): string {
  return part.content ?? (part.toolName ? `
调用 ${part.toolName}
` : '')
}

export function appendWorkflowLogs(logs: Record<string, string>, event: WorkflowNotice): Record<string, string> {
  const payload = deltaSchema.safeParse(event.payload)
  if (!payload.success) return logs
  const tool = event.kind === 'tool.call' ? z.object({ toolName: z.string() }).safeParse(event.payload) : undefined
  const chunk = payload.data.chunk ?? payload.data.delta?.text ?? (tool?.success ? `
调用 ${tool.data.toolName}
` : undefined)
  if (!chunk) return logs
  return { ...logs, [event.nodeId]: ((logs[event.nodeId] ?? '') + chunk).slice(-24_000) }
}

interface Options {
  workflow: WorkflowDocument
  created?: Promise<WorkflowDocument>
  onGraph(workflow: WorkflowDocument): void
  onSnapshot(snapshot: WorkflowSnapshot): void
  onNotice(events: WorkflowNotice[]): void
  onState(state: WebSocketState): void
  onError(message: string | null, conflict: boolean): void
}

export class WorkflowWsAdapter {
  private readonly options: Options
  private readonly socket: WebSocketClient
  private readonly clientId = nanoid()
  private server: WorkflowDocument
  private state: WebSocketState = 'disconnected'
  private pending: CanvasOp[] = []
  private pendingRevision: number | undefined
  private pushing: Batch | undefined
  private pendingName: string | undefined
  private pushingName: { name: string; baseRevision: number; clientOpId: string } | undefined
  private sending: Promise<void> | undefined
  private timer: ReturnType<typeof setTimeout> | undefined
  private snapshotTimer: ReturnType<typeof setTimeout> | undefined
  private generation = 0
  private conflict: string | null = null
  private retryDelay = 0
  private selectedRun: string | undefined
  private snapshotSequence = 0
  private logCursor: string | undefined
  private logJournal: WorkflowNotice[] = []

  constructor(options: Options) {
    this.options = options
    this.server = options.workflow
    try { this.selectedRun = globalThis.sessionStorage?.getItem(`agenthub:workflow-run:${this.server.id}`) ?? undefined } catch {}
    this.socket = new WebSocketClient({
      resolveUrl: async (signal) => {
        await options.created
        const backendPort = await resolveBackendPort(signal)
        return `ws://127.0.0.1:${backendPort}/api/ws/workflows/${encodeURIComponent(this.server.id)}`
      },
      initialize: async ({ request }) => {
        this.acceptSnapshot(snapshotSchema.parse(await request('init', { workflowId: this.server.id, clientId: this.clientId })))
        if (this.selectedRun) this.refreshSoon()
      },
      shouldReconnect: ({ closeCode, error }) => closeCode !== 1008 && closeCode !== 4004
        && !(error instanceof WebSocketRequestError && error.method === 'init' && error.code === 404),
      onStateChange: (state) => {
        this.state = state
        if (state === 'reconnecting' || state === 'disconnected') {
          ++this.generation
          this.sending = undefined
          clearTimeout(this.timer)
          clearTimeout(this.snapshotTimer)
        }
        options.onState(state)
        if (state === 'ready') {
          if (this.conflict) options.onError(this.conflict, true)
          else this.schedule()
        }
      },
      onNotification: ({ method, data }) => {
        if (method === 'canvas.patch') {
          const patch = z.object({ workflow: workflowDocumentSchema, sourceClientId: z.string().optional() }).safeParse(data)
          if (patch.success && patch.data.sourceClientId !== this.clientId) this.acceptGraph(patch.data.workflow, true)
        } else if (method === 'run.status') {
          this.refreshSoon()
        } else if (method === 'node.event') {
          const batch = frameBatchSchema.safeParse(data)
          if (batch.success) {
            const fresh = batch.data.payload.filter((event) => this.isNewNotice(event, this.logCursor))
            this.logJournal.push(...fresh)
            if (this.logJournal.length > 2500) this.logJournal = this.logJournal.slice(-2500)
            options.onNotice(fresh)
          }
          else {
            const event = noticeSchema.safeParse(data)
            if (event.success && event.data.kind !== 'part.delta' && event.data.kind !== 'tool.output.delta') {
              if (event.data.kind === 'tool.call' && this.isNewNotice(event.data, this.logCursor)) {
                this.logJournal.push(event.data)
                options.onNotice([event.data])
              }
              this.refreshSoon()
            }
          }
        }
      },
      onError: (error) => {
        if (this.state === 'reconnecting' || this.state === 'disconnected') cachedBackendPort = null
        if (this.state === 'disconnected') this.options.onError(String(error), false)
      },
    })
  }

  connect() { this.socket.connect() }
  disconnect() { this.socket.disconnect() }

  edit(before: WorkflowDocument, after: WorkflowDocument) {
    const ops = elementChanges(before, after)
    if (ops.length || before.name !== after.name) {
      this.pendingRevision ??= this.server.revision ?? 0
      this.pending = mergeOps([...this.pending, ...ops])
      if (before.name !== after.name) this.pendingName = after.name
    }
    this.schedule()
  }

  async flushEdits() {
    while (this.sending || this.pending.length || this.pushing || this.pendingName !== undefined || this.pushingName) {
      if (this.conflict || this.state !== 'ready') throw new Error('请先完成工作流保存')
      if (this.sending) await this.sending
      else await this.flush()
    }
    return this.server
  }

  async command(method: string, data: Record<string, unknown>) {
    await this.flushEdits()
    const result = await this.socket.request(method, data)
    const run = z.object({ runId: z.string() }).safeParse(result)
    if (run.success) this.selectRun(run.data.runId)
    this.refreshSoon()
    return result
  }

  selectRun(runId: string) {
    this.selectedRun = runId
    try { globalThis.sessionStorage?.setItem(`agenthub:workflow-run:${this.server.id}`, runId) } catch {}
    this.refreshSoon()
  }

  async resolveConflict(keepEdits: boolean) {
    const snapshot = await this.readSnapshot()
    if (!keepEdits) {
      this.pendingName = undefined
      this.pending = []
    } else if (this.pushing) this.pending = mergeOps([...this.pushing.ops, ...this.pending])
    this.pushing = undefined
    this.pushingName = undefined
    this.pendingRevision = keepEdits ? snapshot.revision : undefined
    this.conflict = null
    this.retryDelay = 0
    this.options.onError(null, false)
    this.acceptSnapshot(snapshot)
    this.schedule()
  }

  private acceptGraph(workflow: WorkflowDocument, preservePending: boolean) {
    if ((workflow.revision ?? 0) < (this.server.revision ?? 0)) return
    this.server = workflow
    const ops = preservePending ? [...(this.pushing?.ops ?? []), ...this.pending] : []
    this.options.onGraph(applyOps({ ...this.server, name: this.pendingName ?? this.server.name }, ops))
  }

  private acceptSnapshot(snapshot: WorkflowSnapshot) {
    this.acceptGraph(snapshot.workflow, true)
    this.logCursor = snapshot.eventId
    this.logJournal = this.logJournal.filter((event) => this.isNewNotice(event, this.logCursor))
    this.options.onSnapshot(snapshot)
    this.options.onNotice(this.logJournal)
  }

  private isNewNotice(event: WorkflowNotice, cursor?: string) {
    const previous = cursor && parseEventId(cursor)
    const current = event.eventId && parseEventId(event.eventId)
    return !previous || !current || previous.bootId !== current.bootId || current.seq > previous.seq
  }

  private async readSnapshot() {
    const query = this.selectedRun ? `?runId=${encodeURIComponent(this.selectedRun)}` : ''
    return snapshotSchema.parse(await workflowRequest(`${path(this.server.id)}/snapshot${query}`))
  }

  private refreshSoon() {
    clearTimeout(this.snapshotTimer)
    const generation = this.generation
    const sequence = ++this.snapshotSequence
    this.snapshotTimer = setTimeout(() => {
      void this.readSnapshot().then((result) => {
        if (generation === this.generation && sequence === this.snapshotSequence) this.acceptSnapshot(result)
      }).catch((error) => {
        if (generation === this.generation) this.options.onError(String(error), false)
      })
    }, 120)
  }

  private schedule() {
    if (this.state !== 'ready' || this.conflict || this.sending) return
    clearTimeout(this.timer)
    this.timer = setTimeout(() => { void this.flush().catch(() => {}) }, this.retryDelay || 80)
  }

  private async flush() {
    if (this.state !== 'ready' || this.conflict || this.sending) return
    if (!this.pending.length && !this.pushing && this.pendingName === undefined) return
    clearTimeout(this.timer)
    const generation = this.generation
    const send = this.push().then(() => {
      if (generation !== this.generation) return
      this.retryDelay = 0
      this.options.onError(null, false)
    }).catch((error: unknown) => {
      if (generation !== this.generation) return
      const message = error instanceof Error ? error.message : String(error)
      if (error instanceof WebSocketRequestError && error.code === 409) {
        this.conflict = message
      } else if (error instanceof WebSocketRequestError && error.code >= 400 && error.code < 500) {
        if (error.method === 'element.batch') this.pushing = undefined
        if (error.method === 'workflow.meta.update') {
          if (this.pendingName === this.pushingName?.name) this.pendingName = undefined
          this.pushingName = undefined
        }
        if (!this.pending.length && this.pendingName === undefined) this.pendingRevision = undefined
        this.retryDelay = 0
        this.acceptGraph(this.server, true)
      } else {
        this.retryDelay = Math.min(10_000, this.retryDelay ? this.retryDelay * 2 : 1_000)
      }
      this.options.onError(message, this.conflict !== null)
      throw error
    }).finally(() => {
      if (generation === this.generation) {
        this.sending = undefined
        if (this.pending.length || this.pushing || this.pendingName !== undefined) this.schedule()
      }
    })
    this.sending = send
    await send
  }

  private async push() {
    const generation = this.generation
    if (!this.pushing && this.pending.length) {
      this.pushing = { clientOpId: nanoid(), baseRevision: this.pendingRevision ?? this.server.revision ?? 0, ops: this.pending }
      this.pending = []
    }
    const batch = this.pushing
    if (batch) {
      const { revision } = z.object({ revision: z.number() }).parse(await this.socket.request('element.batch', { ...batch }))
      if (generation !== this.generation) return
      if (this.pendingRevision === batch.baseRevision) this.pendingRevision = revision
      if (revision > (this.server.revision ?? 0)) this.server = { ...applyOps(this.server, batch.ops), revision }
      this.pushing = undefined
    }
    if (!this.pushingName && this.pendingName !== undefined) {
      this.pushingName = { name: this.pendingName, clientOpId: nanoid(), baseRevision: this.pendingRevision ?? this.server.revision ?? 0 }
    }
    const meta = this.pushingName
    if (meta) {
      const { revision } = z.object({ revision: z.number() }).parse(await this.socket.request('workflow.meta.update', meta))
      if (generation !== this.generation) return
      if (this.pendingName === meta.name) this.pendingName = undefined
      if (revision > (this.server.revision ?? 0)) this.server = { ...this.server, name: meta.name, revision }
      this.pushingName = undefined
      this.pendingRevision = revision
    }
    if (!this.pending.length && this.pendingName === undefined) this.pendingRevision = undefined
  }
}
