'use client'

import { ArrowDown, ArrowUp, ChevronDown, ListOrdered, X } from 'lucide-react'
import { useState } from 'react'
import { useShallow } from 'zustand/react/shallow'

import { ComposerBannerItem } from '@/components/chat/composer/ComposerBanner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { abortRun, fetchRuntimeSnapshot, resumeRun, updateQueueItem } from '@/lib/api'
import { cn } from '@/lib/utils'
import type { AgentRunRow } from '@/db/schema'
import type { QueuedRunInput } from '@/shared/types'
import { useAppStore } from '@/stores/app-store'

export function useComposerQueueState(conversationId: string, restoredIds: string[]): {
  items: QueuedRunInput[]
  runs: AgentRunRow[]
} {
  const items = useAppStore(useShallow((s) =>
    (s.runtimeQueueByConv[conversationId] ?? []).filter((item) => !restoredIds.includes(item.id)),
  ))
  const runs = useAppStore(useShallow((s) => Object.values(s.runsByConv[conversationId] ?? {}).filter(
    (run) => run.resumable || run.state === 'sleeping' || run.state === 'waiting_signal',
  )))
  return { items, runs }
}

/** 暂停/恢复态与可折叠待发送队列 Banner（保留 aria-label="运行队列" 兼容 E2E） */
export function ComposerQueueBanner({
  conversationId,
  items,
  runs,
  restore,
}: {
  conversationId: string
  items: QueuedRunInput[]
  runs: AgentRunRow[]
  restore: (items: QueuedRunInput[]) => Promise<void>
}) {
  const [queueOpen, setQueueOpen] = useState(true)
  const [editing, setEditing] = useState<{ id: string; text: string } | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  if (items.length === 0 && runs.length === 0) return null

  const apply = async (action: () => Promise<unknown>) => {
    setError('')
    setBusy(true)
    try {
      await action()
      useAppStore.getState().setRuntimeSnapshot(conversationId, await fetchRuntimeSnapshot(conversationId))
      setEditing(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <ComposerBannerItem>
      <section aria-label="运行队列" className="space-y-1.5">
        {runs.map((run) => (
          <div key={run.id} className="flex items-center justify-between gap-2">
            <span className="font-medium text-foreground/85">
              {run.state === 'paused'
                ? '⏸ 运行已暂停'
                : run.state === 'sleeping'
                  ? '等待重试'
                  : run.state === 'waiting_signal'
                    ? '等待输入或委派结果'
                    : '运行已中断'}
            </span>
            <div className="flex shrink-0 gap-1">
              {run.resumable && (
                <Button size="xs" variant="outline" disabled={busy} onClick={() => void apply(() => resumeRun(conversationId, run.id))}>
                  {run.state === 'paused' ? '继续执行' : '继续运行'}
                </Button>
              )}
              {run.state === 'paused' && (
                <Button size="xs" variant="ghost" disabled={busy} onClick={() => void apply(() => abortRun(run.id))}>
                  彻底结束
                </Button>
              )}
            </div>
          </div>
        ))}

        {items.length > 0 && (
          <div className="space-y-1">
            <button
              type="button"
              aria-expanded={queueOpen}
              onClick={() => setQueueOpen((v) => !v)}
              className="flex w-full items-center gap-1.5 text-left text-[11px] font-medium text-muted-foreground transition-colors hover:text-foreground"
            >
              <ListOrdered className="size-3.5 shrink-0" />
              <span>待发送队列 ({items.length})</span>
              <ChevronDown className={cn('ml-auto size-3.5 transition-transform', !queueOpen && '-rotate-90')} />
            </button>

            {queueOpen && (
              <div className="space-y-1">
                {items.map((item) => (
                  <div
                    key={item.id}
                    className="flex flex-wrap items-center gap-1 rounded-lg bg-muted/45 px-2 py-1"
                    draggable={!busy && editing?.id !== item.id && item.status === 'queued'}
                    onDragStart={(event) => {
                      event.dataTransfer.setData('application/x-agenthub-queue-item', item.id)
                      event.dataTransfer.effectAllowed = 'move'
                    }}
                    onDragOver={(event) => {
                      if (item.status === 'queued' && event.dataTransfer.types.includes('application/x-agenthub-queue-item')) {
                        event.preventDefault()
                      }
                    }}
                    onDrop={(event) => {
                      const id = event.dataTransfer.getData('application/x-agenthub-queue-item')
                      const source = items.find((entry) => entry.id === id && entry.runId === item.runId)
                      if (!source || source.id === item.id) return
                      event.preventDefault()
                      void apply(() => updateQueueItem(source, { beforeId: item.id }))
                    }}
                  >
                    <span className="shrink-0 rounded bg-background/70 px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground">
                      {item.mode === 'steer' ? '插话' : '排队'}
                      {item.status === 'paused' ? ' · 暂停' : item.status === 'returned' ? ' · 草稿' : ''}
                    </span>
                    {editing?.id === item.id ? (
                      <>
                        <Input
                          className="h-6 min-w-36 flex-1 text-xs"
                          aria-label="编辑排队消息"
                          value={editing.text}
                          onChange={(event) => setEditing({ id: item.id, text: event.target.value })}
                        />
                        <Button
                          size="xs"
                          disabled={busy || !editing.text.trim()}
                          onClick={() => void apply(() => updateQueueItem(item, { content: editing.text }))}
                        >
                          保存
                        </Button>
                      </>
                    ) : (
                      <>
                        <span className="min-w-20 flex-1 truncate text-foreground/90" title={item.content}>
                          {item.content || `${item.attachmentIds.length} 个附件`}
                        </span>
                        {item.status === 'queued' && (
                          <>
                            <Button
                              size="icon-xs"
                              variant="ghost"
                              aria-label="向上移动"
                              disabled={busy}
                              onClick={() => void apply(() => updateQueueItem(item, { action: 'up' }))}
                            >
                              <ArrowUp className="size-3" />
                            </Button>
                            <Button
                              size="icon-xs"
                              variant="ghost"
                              aria-label="向下移动"
                              disabled={busy}
                              onClick={() => void apply(() => updateQueueItem(item, { action: 'down' }))}
                            >
                              <ArrowDown className="size-3" />
                            </Button>
                          </>
                        )}
                        {item.status === 'paused' && item.mode === 'follow_up' && (
                          <Button size="xs" variant="ghost" disabled={busy} onClick={() => void apply(() => resumeRun(conversationId, item.runId))}>
                            继续队列
                          </Button>
                        )}
                        {item.status !== 'queued' && (
                          <Button size="xs" variant="ghost" disabled={busy} onClick={() => void apply(() => restore([item]))}>
                            取回草稿
                          </Button>
                        )}
                        <Button size="xs" variant="ghost" disabled={busy} onClick={() => setEditing({ id: item.id, text: item.content })}>
                          编辑
                        </Button>
                        <Button
                          size="icon-xs"
                          variant="ghost"
                          aria-label="取消排队项"
                          disabled={busy}
                          onClick={() => void apply(() => updateQueueItem(item, { action: 'cancel' }))}
                        >
                          <X className="size-3" />
                        </Button>
                      </>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
        {error && <p role="alert" className="text-destructive">{error}</p>}
      </section>
    </ComposerBannerItem>
  )
}
