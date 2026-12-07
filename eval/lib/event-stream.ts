import { createGlobalEventsWsAdapter } from '../../src/lib/ws/global-events-ws.ts'

import type { StreamEvent } from '@/shared/types'

export interface EventStream {
  subscribe(conversationId: string, listener: (event: StreamEvent) => void): () => void
  close(): void
}

export async function openEventStream(baseUrl: string, onError: (err: unknown) => void): Promise<EventStream> {
  const listeners = new Map<string, Set<(event: StreamEvent) => void>>()
  const { promise, resolve } = Promise.withResolvers<void>()
  const client = createGlobalEventsWsAdapter({
    baseUrl,
    onStateChange(state) {
      if (state === 'ready') resolve()
    },
    onEvent({ event }) {
      if (!event.conversationId) return
      for (const listener of listeners.get(event.conversationId) ?? []) listener(event)
    },
    onResync() {
      onError(new Error('AgentHub stream requested resync (server restarted or replay buffer exceeded)'))
    },
    onError,
  })
  client.connect()
  await promise

  return {
    subscribe(conversationId, listener) {
      const set = listeners.get(conversationId) ?? new Set()
      set.add(listener)
      listeners.set(conversationId, set)
      return () => {
        set.delete(listener)
        if (set.size === 0) listeners.delete(conversationId)
      }
    },
    close() {
      client.disconnect()
      listeners.clear()
    },
  }
}
