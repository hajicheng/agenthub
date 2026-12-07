import { nanoid } from 'nanoid'
import { z } from 'zod'

const REQUEST_TIMEOUT = 15_000
const HEARTBEAT_INTERVAL = 15_000

const serverFrame = z.discriminatedUnion('type', [
  z.object({
    type: z.literal('response'), refId: z.string(), method: z.string(), code: z.number().int(),
    message: z.string(), data: z.unknown().optional(), timestamp: z.number(),
  }),
  z.object({
    type: z.literal('notification'), method: z.string(), eventId: z.string().optional(),
    data: z.unknown(), timestamp: z.number(),
  }),
])

type Notification = Extract<z.infer<typeof serverFrame>, { type: 'notification' }>
type Request = (method: string, data?: Record<string, unknown>, timeoutMs?: number) => Promise<unknown>
export type WebSocketState = 'disconnected' | 'connecting' | 'initializing' | 'ready' | 'reconnecting'

export interface WebSocketReconnectContext {
  error: Error
  state: WebSocketState
  closeCode?: number
  closeReason?: string
}

export class WebSocketRequestError extends Error {
  readonly code: number
  readonly method: string

  constructor(method: string, code: number, message: string) {
    super(`WebSocket request failed (${method}, ${code}): ${message}`)
    this.name = 'WebSocketRequestError'
    this.code = code
    this.method = method
  }
}

interface ClientOptions {
  resolveUrl(signal: AbortSignal): string | Promise<string>
  initialize(context: { request: Request }): Promise<void>
  onNotification?(frame: Notification): void
  onStateChange?(state: WebSocketState): void
  onError?(error: unknown): void
  shouldReconnect?(context: WebSocketReconnectContext): boolean
}

interface PendingRequest {
  method: string
  timer: ReturnType<typeof setTimeout>
  resolve(data: unknown): void
  reject(error: Error): void
}

export class WebSocketClient {
  private state: WebSocketState = 'disconnected'
  private connection: AbortController | undefined
  private socket: WebSocket | undefined
  private pendingRequests = new Map<string, PendingRequest>()
  private reconnectTimer: ReturnType<typeof setTimeout> | undefined
  private heartbeatTimer: ReturnType<typeof setTimeout> | undefined
  private reconnectAttempt = 0

  private readonly options: ClientOptions

  constructor(options: ClientOptions) {
    this.options = options
  }

  connect(): void {
    if (this.state !== 'disconnected') return
    globalThis.window?.addEventListener('online', this.reconnectNow)
    globalThis.document?.addEventListener('visibilitychange', this.onVisibilityChange)
    void this.open()
  }

  disconnect(): void {
    this.stop(new Error('WebSocket disconnected'))
  }

  request: Request = (method, data, timeoutMs) => {
    if (this.state !== 'ready') return Promise.reject(new Error('WebSocket is not ready'))
    return this.send(method, data, timeoutMs)
  }

  private stop(error: Error): void {
    globalThis.window?.removeEventListener('online', this.reconnectNow)
    globalThis.document?.removeEventListener('visibilitychange', this.onVisibilityChange)
    clearTimeout(this.reconnectTimer)
    this.reconnectAttempt = 0
    this.closeConnection(error)
    this.setState('disconnected')
  }

  private setState(state: WebSocketState): void {
    if (this.state === state) return
    this.state = state
    this.options.onStateChange?.(state)
  }

  private readonly onVisibilityChange = () => {
    if (globalThis.document.visibilityState === 'visible') this.reconnectNow()
  }

  private readonly reconnectNow = () => {
    if (this.state !== 'reconnecting') return
    clearTimeout(this.reconnectTimer)
    void this.open()
  }

  private async open(): Promise<void> {
    const connection = new AbortController()
    this.connection = connection
    const { signal } = connection
    const fail = (error: unknown) => this.fail(connection, error)
    const connectTimer = setTimeout(() => fail(new Error('WebSocket connection timed out')), REQUEST_TIMEOUT)
    signal.addEventListener('abort', () => clearTimeout(connectTimer), { once: true })
    this.setState('connecting')
    try {
      const url = await this.options.resolveUrl(signal)
      if (signal.aborted) return
      const socket = new WebSocket(url)
      this.socket = socket
      socket.addEventListener('open', () => {
        clearTimeout(connectTimer)
        void this.initialize(connection).catch(fail)
      }, { signal })
      socket.addEventListener('message', (event) => this.receive(event.data), { signal })
      // Browsers dispatch close after a transport error, with the code needed for retry policy.
      socket.addEventListener('close', (event) => {
        this.fail(connection, new Error(`WebSocket closed (${event.code})`), event)
      }, { signal })
    } catch (error) {
      fail(error)
    }
  }

  private async initialize(connection: AbortController): Promise<void> {
    this.setState('initializing')
    await this.options.initialize({ request: (method, data, timeoutMs) => {
      if (this.connection !== connection) return Promise.reject(new Error('WebSocket initialization was cancelled'))
      return this.send(method, data, timeoutMs)
    } })
    if (this.connection !== connection) return
    this.reconnectAttempt = 0
    this.setState('ready')
    this.scheduleHeartbeat(connection)
  }

  private scheduleHeartbeat(connection: AbortController): void {
    if (this.connection !== connection) return
    this.heartbeatTimer = setTimeout(() => {
      void this.request('ping').then(
        () => this.scheduleHeartbeat(connection),
        (error: unknown) => this.fail(connection, error),
      )
    }, HEARTBEAT_INTERVAL)
  }

  private send(method: string, data = {}, timeoutMs = REQUEST_TIMEOUT): Promise<unknown> {
    const socket = this.socket
    if (socket?.readyState !== WebSocket.OPEN) return Promise.reject(new Error('WebSocket is not open'))
    const id = nanoid()
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pendingRequests.delete(id)
        reject(new Error(`WebSocket request timed out (${method})`))
      }, timeoutMs)
      this.pendingRequests.set(id, { method, timer, resolve, reject })
      try {
        socket.send(JSON.stringify({ type: 'request', id, method, data, timestamp: Date.now() }))
      } catch (error) {
        clearTimeout(timer)
        this.pendingRequests.delete(id)
        reject(error)
      }
    })
  }

  private receive(raw: unknown): void {
    if (typeof raw !== 'string') return
    let decoded: unknown
    try {
      decoded = JSON.parse(raw)
    } catch {
      return
    }
    const frame = serverFrame.safeParse(decoded)
    if (!frame.success) return
    const { data } = frame
    if (data.type === 'notification') {
      this.options.onNotification?.(data)
      return
    }
    const pending = this.pendingRequests.get(data.refId)
    if (!pending || pending.method !== data.method) return
    clearTimeout(pending.timer)
    this.pendingRequests.delete(data.refId)
    if (data.code === 0) pending.resolve(data.data)
    else pending.reject(new WebSocketRequestError(data.method, data.code, data.message))
  }

  private fail(connection: AbortController, error: unknown, close?: CloseEvent): void {
    if (this.connection !== connection) return
    const cause = error instanceof Error ? error : new Error(String(error))
    const retry = this.options.shouldReconnect?.({
      error: cause,
      state: this.state,
      closeCode: close?.code,
      closeReason: close?.reason,
    }) ?? (close?.code !== 1008)
    if (retry) {
      this.closeConnection(cause)
      const delay = Math.min(10_000, 1000 * 2 ** this.reconnectAttempt++)
      this.reconnectTimer = setTimeout(this.reconnectNow, delay)
      this.setState('reconnecting')
    } else {
      this.stop(cause)
    }
    this.options.onError?.(error)
  }

  private closeConnection(error: Error): void {
    this.connection?.abort()
    this.connection = undefined
    clearTimeout(this.heartbeatTimer)
    this.socket?.close()
    this.socket = undefined
    for (const pending of this.pendingRequests.values()) {
      clearTimeout(pending.timer)
      pending.reject(error)
    }
    this.pendingRequests.clear()
  }
}
