import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { createGlobalEventsWsAdapter } from './global-events-ws'
import { WebSocketClient, type WebSocketState } from './websocket-client'
import { WorkflowWsAdapter } from './workflow-ws-service'
import type { WorkflowDocument } from '@/lib/workflow-model'

class TestSocket extends EventTarget {
  static OPEN = 1
  static current: TestSocket
  readyState = 0
  sent: { id: string; method: string; data: Record<string, unknown> }[] = []

  constructor(readonly url: string) {
    super()
    TestSocket.current = this
  }

  send(raw: string) { this.sent.push(JSON.parse(raw)) }
  open() { this.readyState = 1; this.dispatchEvent(new Event('open')) }
  close(code = 1006, reason = '') {
    this.readyState = 3
    this.dispatchEvent(Object.assign(new Event('close'), { code, reason }))
  }

  respond(index: number, data?: unknown, overrides = {}) {
    const { id, method } = this.sent[index]
    this.deliver({ type: 'response', refId: id, method, code: 0, message: 'OK', data, ...overrides })
  }

  deliver(frame: unknown) {
    this.dispatchEvent(new MessageEvent('message', { data: JSON.stringify({ timestamp: 0, ...Object(frame) }) }))
  }
}

async function openSocket(): Promise<TestSocket> {
  await vi.advanceTimersByTimeAsync(0)
  const socket = TestSocket.current
  socket.open()
  return socket
}

describe('WebSocketClient', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.stubGlobal('WebSocket', TestSocket)
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('gates requests behind initialization and matches replies by id and method', async () => {
    const states: WebSocketState[] = []
    const client = new WebSocketClient({
      resolveUrl: () => 'ws://localhost',
      initialize: async ({ request }) => { await request('init') },
      onStateChange: (state) => states.push(state),
    })
    client.connect()
    const socket = await openSocket()
    await expect(client.request('update')).rejects.toThrow('not ready')
    socket.respond(0, null, { method: 'other' })
    expect(states.at(-1)).toBe('initializing')
    socket.respond(0)
    await vi.advanceTimersByTimeAsync(0)
    const first = client.request('update')
    const second = client.request('update')
    socket.respond(2, 'second')
    socket.respond(1, 'first')
    await expect(Promise.all([first, second])).resolves.toEqual(['first', 'second'])
    client.disconnect()
    expect(states).toEqual(['connecting', 'initializing', 'ready', 'disconnected'])
  })

  it('times out requests, rejects in-flight work on disconnect, and reinitializes after backoff', async () => {
    const client = new WebSocketClient({
      resolveUrl: () => 'ws://localhost',
      initialize: async ({ request }) => { await request('init') },
    })
    client.connect()
    const socket = await openSocket()
    socket.respond(0)
    await vi.advanceTimersByTimeAsync(0)
    const timed = expect(client.request('slow', {}, 20)).rejects.toThrow('timed out (slow)')
    await vi.advanceTimersByTimeAsync(20)
    await timed
    const pending = expect(client.request('update')).rejects.toThrow('WebSocket closed')
    socket.close()
    await pending
    await vi.advanceTimersByTimeAsync(999)
    expect(TestSocket.current).toBe(socket)
    await vi.advanceTimersByTimeAsync(1)
    const next = await openSocket()
    expect(next.sent[0].method).toBe('init')
    next.respond(0)
    await vi.advanceTimersByTimeAsync(15_000)
    expect(next.sent[1].method).toBe('ping')
    client.disconnect()
    await vi.advanceTimersByTimeAsync(15_000)
    expect(TestSocket.current).toBe(next)
  })

  it('exposes a structured business error without disconnecting the socket', async () => {
    const client = new WebSocketClient({
      resolveUrl: () => 'ws://localhost',
      initialize: async ({ request }) => { await request('init') },
    })
    client.connect()
    const socket = await openSocket()
    socket.respond(0)
    await vi.advanceTimersByTimeAsync(0)
    const conflict = expect(client.request('element.batch')).rejects.toMatchObject({
      name: 'WebSocketRequestError', code: 409, method: 'element.batch',
    })
    socket.respond(1, null, { code: 409, message: 'Conflict' })
    await conflict
    const next = client.request('element.batch')
    socket.respond(2, 'saved')
    await expect(next).resolves.toBe('saved')
    client.disconnect()
  })

  it.each([1008, 4004])('can stop reconnecting after close code %i', async (code) => {
    const states: WebSocketState[] = []
    const shouldReconnect = vi.fn(({ closeCode }: { closeCode?: number }) => closeCode !== 4004)
    const client = new WebSocketClient({
      resolveUrl: () => 'ws://localhost',
      initialize: async ({ request }) => { await request('init') },
      onStateChange: (state) => states.push(state),
      ...(code === 4004 ? { shouldReconnect } : {}),
    })
    client.connect()
    const socket = await openSocket()
    socket.dispatchEvent(new Event('error'))
    socket.close(code, 'Rejected')
    await vi.advanceTimersByTimeAsync(15_000)
    expect(states.at(-1)).toBe('disconnected')
    expect(TestSocket.current).toBe(socket)
    if (code === 4004) expect(shouldReconnect).toHaveBeenCalledWith(expect.objectContaining({
      closeCode: 4004, closeReason: 'Rejected', state: 'initializing',
    }))
    client.connect()
    expect(await openSocket()).not.toBe(socket)
    client.disconnect()
  })

  it('discovers the port, resumes from the last event, and orders resync before live notifications', async () => {
    const seen: string[] = []
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ backendPort: 8123 })))
    const client = createGlobalEventsWsAdapter({ onEvent: ({ id }) => seen.push(id), onResync: () => seen.push('resync') })
    const event = (eventId: string) => ({ type: 'notification', method: 'stream.event', eventId,
      data: { type: 'message.end', timestamp: 0, conversationId: 'c', messageId: 'm' } })
    client.connect()
    const socket = await openSocket()
    expect(socket.url).toBe('ws://127.0.0.1:8123/api/ws/events')
    expect(socket.sent[0].data).toEqual({ lastEventId: null })
    socket.respond(0, { mode: 'replay', latestEventId: 'boot-0' })
    await vi.advanceTimersByTimeAsync(0)
    socket.deliver(event('boot-1'))
    socket.close()
    await vi.advanceTimersByTimeAsync(1000)
    const retry = await openSocket()
    expect(retry.sent[0].data).toEqual({ lastEventId: 'boot-1' })
    retry.deliver(event('boot-2'))
    retry.respond(0, { mode: 'replay', latestEventId: 'boot-2' })
    retry.deliver(event('boot-3'))
    await vi.advanceTimersByTimeAsync(0)
    retry.close()
    await vi.advanceTimersByTimeAsync(1000)
    const restarted = await openSocket()
    expect(restarted.sent[0].data).toEqual({ lastEventId: 'boot-3' })
    restarted.respond(0, { mode: 'resync', latestEventId: 'new-0' })
    restarted.deliver(event('new-1'))
    await vi.advanceTimersByTimeAsync(0)
    expect(seen).toEqual(['boot-1', 'boot-2', 'boot-3', 'resync', 'new-1'])
    restarted.close()
    await vi.advanceTimersByTimeAsync(1000)
    expect((await openSocket()).sent[0].data).toEqual({ lastEventId: 'new-1' })
    client.disconnect()
  })
})

describe('WorkflowWsAdapter', () => {
  const workflow: WorkflowDocument = { id: 'wf-test', name: 'Test workflow', description: '', revision: 0, updatedAt: 0,
    nodes: [{ id: 'start', type: 'workflowNode', position: { x: 0, y: 0 }, data: { kind: 'start', title: 'Start', description: '' } }], edges: [] }
  const moved: WorkflowDocument = { ...workflow, nodes: [{ ...workflow.nodes[0], position: { x: 20, y: 40 } }] }
  const snapshot = (document: WorkflowDocument) => ({ workflow: document, revision: document.revision,
    eventId: 'boot-0', activeRun: null, runs: [], nodeRuns: [], approvals: [], logs: {}, availableAgents: [] })

  beforeEach(() => {
    vi.useFakeTimers()
    vi.stubGlobal('WebSocket', TestSocket)
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ backendPort: 8123 })))
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('retries the original batch ID and revision when its acknowledgement is lost', async () => {
    const onGraph = vi.fn()
    const adapter = new WorkflowWsAdapter({ workflow, onGraph, onSnapshot: vi.fn(), onNotice: vi.fn(), onState: vi.fn(), onError: vi.fn() })
    adapter.connect()
    const first = await openSocket()
    first.respond(0, snapshot(workflow))
    await vi.advanceTimersByTimeAsync(0)
    adapter.edit(workflow, moved)
    await vi.advanceTimersByTimeAsync(80)
    expect(first.sent[1]).toMatchObject({ method: 'element.batch', data: { baseRevision: 0 } })
    first.close()
    await vi.advanceTimersByTimeAsync(1000)
    const second = await openSocket()
    second.respond(0, snapshot({ ...moved, revision: 1 }))
    await vi.advanceTimersByTimeAsync(80)
    expect(second.sent[1].data).toEqual(first.sent[1].data)
    second.respond(1, { revision: 1 })
    await vi.advanceTimersByTimeAsync(80)
    expect(second.sent).toHaveLength(2)
    expect(onGraph).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 1 }))
    adapter.disconnect()
  })

  it('preserves unsaved edits and their base revision when another tab updates the graph', async () => {
    const onGraph = vi.fn()
    const onError = vi.fn()
    const adapter = new WorkflowWsAdapter({ workflow, onGraph, onError, onSnapshot: vi.fn(), onNotice: vi.fn(), onState: vi.fn() })
    adapter.connect()
    const socket = await openSocket()
    socket.respond(0, snapshot(workflow))
    await vi.advanceTimersByTimeAsync(0)
    adapter.edit(workflow, moved)
    socket.deliver({ type: 'notification', method: 'canvas.patch', data: { workflow: { ...workflow, revision: 1 } } })
    await vi.advanceTimersByTimeAsync(80)
    expect(onGraph).toHaveBeenLastCalledWith(expect.objectContaining({ nodes: moved.nodes, revision: 1 }))
    expect(socket.sent[1].data.baseRevision).toBe(0)
    socket.respond(1, null, { code: 409, message: 'Workflow revision changed' })
    await vi.advanceTimersByTimeAsync(0)
    expect(onError).toHaveBeenCalledWith(expect.stringContaining('Workflow revision changed'), true)
    adapter.disconnect()
  })

  it('rolls back a rejected batch and allows the next edit to save', async () => {
    const onGraph = vi.fn()
    const onError = vi.fn()
    const adapter = new WorkflowWsAdapter({ workflow, onGraph, onError, onSnapshot: vi.fn(), onNotice: vi.fn(), onState: vi.fn() })
    adapter.connect()
    const socket = await openSocket()
    socket.respond(0, snapshot(workflow))
    await vi.advanceTimersByTimeAsync(0)
    adapter.edit(workflow, moved)
    await vi.advanceTimersByTimeAsync(80)
    socket.respond(1, null, { code: 422, message: 'Invalid node' })
    await vi.advanceTimersByTimeAsync(0)
    expect(onError).toHaveBeenLastCalledWith(expect.stringContaining('Invalid node'), false)
    expect(onGraph).toHaveBeenLastCalledWith(expect.objectContaining({ nodes: workflow.nodes }))
    adapter.edit(workflow, moved)
    await vi.advanceTimersByTimeAsync(80)
    expect(socket.sent[2].data.clientOpId).not.toBe(socket.sent[1].data.clientOpId)
    socket.respond(2, { revision: 1 })
    adapter.disconnect()
  })

  it('retries a timed-out save with the original operation ID', async () => {
    const onError = vi.fn()
    const adapter = new WorkflowWsAdapter({ workflow, onError, onGraph: vi.fn(), onSnapshot: vi.fn(), onNotice: vi.fn(), onState: vi.fn() })
    adapter.connect()
    const socket = await openSocket()
    socket.respond(0, snapshot(workflow))
    await vi.advanceTimersByTimeAsync(0)
    adapter.edit(workflow, moved)
    await vi.advanceTimersByTimeAsync(15_080)
    expect(onError).toHaveBeenLastCalledWith(expect.stringContaining('timed out'), false)
    const ping = socket.sent.findIndex((frame) => frame.method === 'ping')
    if (ping !== -1) socket.respond(ping)
    await vi.advanceTimersByTimeAsync(2_000)
    const saves = socket.sent.filter((frame) => frame.method === 'element.batch')
    expect(saves).toHaveLength(2)
    expect(saves[1].data).toEqual(saves[0].data)
    adapter.disconnect()
  })
})
