import { z } from 'zod'

import type { StreamEvent } from '../../shared/types'
import type { QueuedStreamEvent } from '../stream-resync'
import { WebSocketClient, type WebSocketState } from './websocket-client.ts'

const eventId = z.string().regex(/^[a-z0-9]+-\d+$/)
const health = z.object({ backendPort: z.number().int().min(1).max(65535) })
const initialization = z.object({ mode: z.enum(['replay', 'resync']), latestEventId: eventId })
const streamEvent = z.looseObject({ type: z.string().min(1), timestamp: z.number(), conversationId: z.string().min(1).optional() })

interface GlobalEventsOptions {
  baseUrl?: string
  onEvent(entry: QueuedStreamEvent): void
  onResync(): void
  onStateChange?(state: WebSocketState): void
  onError?(error: unknown): void
}

export function createGlobalEventsWsAdapter(options: GlobalEventsOptions): WebSocketClient {
  let lastEventId: string | null = null
  let replay: QueuedStreamEvent[] | null = null

  return new WebSocketClient({
    async resolveUrl(signal) {
      const discoveryUrl = options.baseUrl ? new URL('/api/health', options.baseUrl) : '/api/health'
      const response = await fetch(discoveryUrl, { cache: 'no-store', signal })
      if (!response.ok) throw new Error(`AgentHub /api/health responded ${response.status}`)
      const { backendPort } = health.parse(await response.json())
      return `ws://127.0.0.1:${backendPort}/api/ws/events`
    },
    async initialize({ request }) {
      const received: QueuedStreamEvent[] = []
      replay = received
      try {
        const result = initialization.parse(await request('init', { lastEventId }))
        if (result.mode === 'resync') options.onResync()
        received.forEach(options.onEvent)
        lastEventId = received.at(-1)?.id ?? result.latestEventId
      } finally {
        if (replay === received) replay = null
      }
    },
    onNotification(frame) {
      if (frame.method !== 'stream.event') return
      const id = eventId.safeParse(frame.eventId)
      const event = streamEvent.safeParse(frame.data)
      if (!id.success || !event.success) return
      const entry = { id: id.data, event: event.data as StreamEvent }
      if (replay) replay.push(entry)
      else {
        options.onEvent(entry)
        lastEventId = entry.id
      }
    },
    onStateChange: options.onStateChange,
    onError: options.onError,
  })
}
