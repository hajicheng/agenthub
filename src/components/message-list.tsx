'use client'

import { grouped, visibleChatMessages } from '@/lib/message-group'

import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'

import { ScrollToEndButton } from '@/components/chat/timeline/ScrollToEndButton'
import { TimelineMinimap } from '@/components/chat/timeline/TimelineMinimap'
import { MessageItem } from '@/components/message-item'
import { ScrollArea } from '@/components/ui/scroll-area'
import type { MessageRow } from '@/db/schema'
import { fetchMessages } from '@/lib/api'
import { useAppStore, useMessagesForConversation } from '@/stores/app-store'

const STICKY_BOTTOM_THRESHOLD_PX = 120
const STREAM_SCROLL_THROTTLE_MS = 80

function MessageListImpl({
  conversationId,
  hideEmptyPlaceholder = false,
}: {
  conversationId: string
  hideEmptyPlaceholder?: boolean
}) {
  const history = useMessagesForConversation(conversationId)
  const messages = useMemo(() => visibleChatMessages(history), [history])
  const setMessagesForConversation = useAppStore((s) => s.setMessagesForConversation)
  const messageIdsByConv = useAppStore((s) => s.messageIdsByConv[conversationId])
  const [scrollButtonConvId, setScrollButtonConvId] = useState<string | null>(null)
  const showScrollToEnd = scrollButtonConvId === conversationId

  const { latestUserId, latestAgentId } = useMemo(() => {
    let userId: string | null = null
    let agentId: string | null = null
    for (let i = messages.length - 1; i >= 0; i--) {
      const m = messages[i]
      if (!userId && m.role === 'user') userId = m.id
      if (!agentId && m.role === 'agent' && !m.parentRunId) agentId = m.id
      if (userId && agentId) break
    }
    return { latestUserId: userId, latestAgentId: agentId }
  }, [messages])

  const laneRef = useRef<HTMLDivElement>(null)
  const viewportRef = useRef<HTMLDivElement>(null)
  const scrollFrameRef = useRef<number | null>(null)
  const scrollTimerRef = useRef<number | null>(null)
  const stickToBottomRef = useRef(true)
  const autoScrollingRef = useRef(false)
  const autoScrollTimerRef = useRef<number | null>(null)
  const initialScrolledConvRef = useRef<string | null>(null)
  const lastMessageIdRef = useRef<string | null>(null)
  const lastMessage = messages[messages.length - 1]
  const lastMessageId = lastMessage?.id ?? null
  const lastMessageRole = lastMessage?.role ?? null
  const lastMessageStatus = lastMessage?.status ?? null
  const lastMessagePartCount = lastMessage?.parts.length ?? 0
  const lastMessageContentLength = getMessageContentLength(lastMessage)
  const hasMessages = messages.length > 0

  const clearAutoScrolling = useCallback(() => {
    autoScrollingRef.current = false
    if (autoScrollTimerRef.current !== null) {
      window.clearTimeout(autoScrollTimerRef.current)
      autoScrollTimerRef.current = null
    }
  }, [])

  const cancelScheduledScroll = useCallback(() => {
    if (scrollTimerRef.current !== null) {
      window.clearTimeout(scrollTimerRef.current)
      scrollTimerRef.current = null
    }
    if (scrollFrameRef.current !== null) {
      window.cancelAnimationFrame(scrollFrameRef.current)
      scrollFrameRef.current = null
    }
  }, [])

  const scheduleScrollToBottom = useCallback(
    (force = false) => {
      if (!force && !stickToBottomRef.current) return
      if (force) cancelScheduledScroll()
      if (scrollTimerRef.current !== null || scrollFrameRef.current !== null) return

      const delay = force ? 0 : STREAM_SCROLL_THROTTLE_MS
      scrollTimerRef.current = window.setTimeout(() => {
        scrollTimerRef.current = null
        scrollFrameRef.current = window.requestAnimationFrame(() => {
          scrollFrameRef.current = null
          const viewport = viewportRef.current
          if (!viewport) return

          viewport.scrollTop = viewport.scrollHeight
          stickToBottomRef.current = true
        })
      }, delay)
    },
    [cancelScheduledScroll],
  )

  useLayoutEffect(() => {
    stickToBottomRef.current = true
    clearAutoScrolling()
    initialScrolledConvRef.current = null
    lastMessageIdRef.current = null
    cancelScheduledScroll()
    return () => {
      clearAutoScrolling()
      cancelScheduledScroll()
    }
  }, [cancelScheduledScroll, clearAutoScrolling, conversationId])

  const isStreamingAny = useMemo(
    () => messages.some((m) => m.status === 'streaming'),
    [messages],
  )

  const scrollToEndSmooth = useCallback(() => {
    const viewport = viewportRef.current
    if (!viewport) return
    clearAutoScrolling()
    stickToBottomRef.current = true
    autoScrollingRef.current = true
    setScrollButtonConvId(null)
    viewport.scrollTo({ top: viewport.scrollHeight, behavior: 'smooth' })
    autoScrollTimerRef.current = window.setTimeout(() => {
      autoScrollingRef.current = false
      autoScrollTimerRef.current = null
      const el = viewportRef.current
      if (!el) return
      const near = isNearBottom(el)
      stickToBottomRef.current = near
      setScrollButtonConvId(!near && el.scrollHeight > el.clientHeight + STICKY_BOTTOM_THRESHOLD_PX ? conversationId : null)
    }, 600)
  }, [clearAutoScrolling, conversationId])

  useEffect(() => {
    const viewport = viewportRef.current
    if (!viewport) return

    const updateStickiness = () => {
      const near = isNearBottom(viewport)
      if (autoScrollingRef.current) {
        if (near) clearAutoScrolling()
        return
      }
      stickToBottomRef.current = near
      setScrollButtonConvId(
        !near && viewport.scrollHeight > viewport.clientHeight + STICKY_BOTTOM_THRESHOLD_PX ? conversationId : null,
      )
    }

    const cancelOnUserUpwardScroll = (event: WheelEvent) => {
      if (event.deltaY < 0 && autoScrollingRef.current) clearAutoScrolling()
    }
    const cancelOnTouch = () => {
      if (autoScrollingRef.current) clearAutoScrolling()
    }

    viewport.addEventListener('scroll', updateStickiness, { passive: true })
    viewport.addEventListener('wheel', cancelOnUserUpwardScroll, { passive: true })
    viewport.addEventListener('touchstart', cancelOnTouch, { passive: true })
    const frame = window.requestAnimationFrame(updateStickiness)
    return () => {
      viewport.removeEventListener('scroll', updateStickiness)
      viewport.removeEventListener('wheel', cancelOnUserUpwardScroll)
      viewport.removeEventListener('touchstart', cancelOnTouch)
      window.cancelAnimationFrame(frame)
    }
  }, [clearAutoScrolling, conversationId, hasMessages])

  useEffect(() => {
    if (messageIdsByConv) return
    let cancelled = false
    fetchMessages(conversationId)
      .then((list) => {
        if (!cancelled) setMessagesForConversation(conversationId, list)
      })
      .catch((err) => {
        console.error('[MessageList] fetch failed', err)
      })
    return () => {
      cancelled = true
    }
  }, [conversationId, messageIdsByConv, setMessagesForConversation])

  useLayoutEffect(() => {
    if (messages.length === 0) return

    const needsInitialScroll = initialScrolledConvRef.current !== conversationId
    const previousLastMessageId = lastMessageIdRef.current
    const isNewUserMessage =
      lastMessageRole === 'user' &&
      previousLastMessageId !== null &&
      previousLastMessageId !== lastMessageId

    if (needsInitialScroll) {
      initialScrolledConvRef.current = conversationId
      scheduleScrollToBottom(true)
    } else if (isNewUserMessage) {
      scheduleScrollToBottom(true)
    } else {
      scheduleScrollToBottom()
    }

    lastMessageIdRef.current = lastMessageId
  }, [
    conversationId,
    lastMessageContentLength,
    lastMessageId,
    lastMessagePartCount,
    lastMessageRole,
    lastMessageStatus,
    messages.length,
    scheduleScrollToBottom,
  ])

  useLayoutEffect(() => {
    const lane = laneRef.current
    const viewport = viewportRef.current
    if (!lane || !viewport) return
    const resize = new ResizeObserver((entries) => {
      if (entries.some((entry) => entry.target === viewport)) {
        if (stickToBottomRef.current) {
          viewport.scrollTop = viewport.scrollHeight
          return
        }
        const near = isNearBottom(viewport)
        stickToBottomRef.current = near
        setScrollButtonConvId(
          !near && viewport.scrollHeight > viewport.clientHeight + STICKY_BOTTOM_THRESHOLD_PX ? conversationId : null,
        )
        return
      }
      scheduleScrollToBottom()
    })
    resize.observe(lane, { box: 'border-box' })
    resize.observe(viewport, { box: 'border-box' })
    return () => resize.disconnect()
  }, [conversationId, hasMessages, scheduleScrollToBottom])

  if (messages.length === 0) {
    if (hideEmptyPlaceholder) return null
    return (
      <div className="flex min-h-0 flex-1 items-center justify-center p-8 text-sm text-muted-foreground">
        还没有消息，发一条试试。
      </div>
    )
  }

  return (
    <div className="relative z-0 flex min-h-0 flex-1 flex-col">
      <TimelineMinimap conversationId={conversationId} messages={messages} viewportRef={viewportRef} />
      <ScrollArea className="topbar-scroll-fade min-h-0 flex-1" viewportRef={viewportRef}>
        <div ref={laneRef} className="chat-content-lane pt-6 pb-6">
          {messages.map((m, i) => (
            <MessageItem
              key={m.id}
              message={m}
              groupedWithPrev={grouped(messages[i - 1], m)}
              groupedWithNext={grouped(messages[i], messages[i + 1])}
              isLatestUser={m.id === latestUserId}
              isLatestAgent={m.id === latestAgentId}
            />
          ))}
        </div>
      </ScrollArea>
      <ScrollToEndButton
        visible={showScrollToEnd}
        streaming={isStreamingAny}
        onClick={scrollToEndSmooth}
      />
    </div>
  )
}

export const MessageList = memo(MessageListImpl)
MessageList.displayName = 'MessageList'

function isNearBottom(el: HTMLElement): boolean {
  return el.scrollHeight - el.scrollTop - el.clientHeight <= STICKY_BOTTOM_THRESHOLD_PX
}

function getMessageContentLength(message: MessageRow | undefined): number {
  if (!message) return 0
  let length = 0
  for (const part of message.parts) {
    switch (part.type) {
      case 'text':
      case 'thinking':
      case 'code':
        length += part.content.length
        break
      default:
        break
    }
  }
  return length
}
