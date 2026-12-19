'use client'

import { useEffect } from 'react'

import {
  fetchAgents,
  fetchConversations,
  fetchMessagesSnapshot,
  fetchPendingBashCommands,
  fetchPendingDispatchPlans,
  fetchPendingQuestions,
  fetchPendingWrites,
} from '@/lib/api'
import { createStreamEventBatcher } from '@/lib/stream-batcher'
import { selectEventsAfterSnapshot, type QueuedStreamEvent } from '@/lib/stream-resync'
import { createGlobalEventsWsAdapter } from '@/lib/ws/global-events-ws'
import { fetchActiveWorkflowRuns } from '@/lib/ws/workflow-ws-service'
import { useAppStore } from '@/stores/app-store'

let refCount = 0
let resyncQueue: QueuedStreamEvent[] | null = null
let workflowSummariesLoaded = false

const eventBatcher = createStreamEventBatcher({
  onFlush: (events) => useAppStore.getState().applyEvents(events),
})

const eventsWs = createGlobalEventsWsAdapter({
  onStateChange: (state) => {
    useAppStore.getState().setStreamConnected(state === 'ready')
    if (state === 'ready' && !workflowSummariesLoaded) {
      workflowSummariesLoaded = true
      void fetchActiveWorkflowRuns().then((events) => useAppStore.getState().applyEvents(events)).catch(() => {
        workflowSummariesLoaded = false
      })
    }
  },
  onResync: () => { void resyncFromSnapshot() },
  onEvent(entry) {
    if (resyncQueue) resyncQueue.push(entry)
    else eventBatcher.push(entry.event)
  },
})

async function resyncFromSnapshot(): Promise<void> {
  eventBatcher.clear()
  const queued: QueuedStreamEvent[] = []
  resyncQueue = queued
  const store = useAppStore.getState()
  store.resetForStreamResync()
  const convId = store.activeConversationId

  let snapshotEventId: string | null = null
  try {
    const [conversations, agents, snapshot, workflowRuns] = await Promise.all([
      fetchConversations(),
      fetchAgents().catch(() => null),
      convId ? fetchMessagesSnapshot(convId) : Promise.resolve(null),
      fetchActiveWorkflowRuns().catch(() => []),
      convId ? refreshPendingFor(convId, queued) : Promise.resolve(),
    ])
    if (resyncQueue !== queued) return
    const s = useAppStore.getState()
    s.setConversations(conversations)
    if (agents) s.setAgents(agents)
    s.applyEvents(workflowRuns)
    if (convId && snapshot) {
      s.setMessagesForConversation(convId, snapshot.messages)
      if (snapshot.runtime) s.setRuntimeSnapshot(convId, snapshot.runtime)
      snapshotEventId = snapshot.eventId
    }
  } catch (err) {
    console.error('[StreamProvider] resync snapshot fetch failed', err)
  }
  if (resyncQueue !== queued) return

  resyncQueue = null
  const { applyEvents } = useAppStore.getState()
  const events = snapshotEventId
    ? selectEventsAfterSnapshot(queued, snapshotEventId, convId)
    : queued.map((q) => q.event)
  applyEvents(events)
}

async function refreshPendingFor(conversationId: string, queued: QueuedStreamEvent[]): Promise<void> {
  const [writes, bashCommands, questions, plans] = await Promise.all([
    fetchPendingWrites(conversationId),
    fetchPendingBashCommands(conversationId),
    fetchPendingQuestions(conversationId),
    fetchPendingDispatchPlans(conversationId),
  ])
  if (resyncQueue !== queued) return
  const s = useAppStore.getState()
  s.setPendingWritesForConversation(conversationId, writes.filter((write) => !write.unified))
  s.setPendingBashCommandsForConversation(conversationId, bashCommands.filter((command) => !command.unified))
  s.setPendingQuestionsForConversation(conversationId, questions)
  s.setPendingDispatchPlansForConversation(conversationId, plans.filter((plan) => !plan.unified))
}

export function StreamProvider({ children }: { children: React.ReactNode }) {
  useEffect(() => {
    refCount++
    eventsWs.connect()

    return () => {
      refCount--
      queueMicrotask(() => {
        if (refCount !== 0) return
        eventsWs.disconnect()
        eventBatcher.clear()
        resyncQueue = null
      })
    }
  }, [])

  return <>{children}</>
}
