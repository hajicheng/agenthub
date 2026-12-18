'use client'

import { useEffect, useRef, useState } from 'react'

import { isBashAttentionResult } from '@/components/chat/work-log/tool-values'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { backgroundTool, fetchToolLog } from '@/lib/api'
import { useAppStore } from '@/stores/app-store'

export function BashLiveOutput({ conversationId, callId, completion, collapsed = false }: {
  conversationId: string
  callId: string
  completion?: { result: unknown; isError: boolean }
  collapsed?: boolean
}) {
  const live = useAppStore((s) => s.liveToolOutputByCallId[callId])
  const runId = useAppStore((s) => live?.runId ?? Object.values(s.messages).find((message) =>
    message.conversationId === conversationId && message.parts.some((part) => part.type === 'tool_use' && part.callId === callId),
  )?.runId)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [log, setLog] = useState<string | null>(null)
  const terminal = useRef<HTMLPreElement>(null)
  const follow = useRef(true)
  const text = [live?.stdout, live?.stderr].filter(Boolean).join('\n')
  const result = completion?.result !== null && typeof completion?.result === 'object'
    ? completion.result as Record<string, unknown> : null

  useEffect(() => {
    if (terminal.current && follow.current) terminal.current.scrollTop = terminal.current.scrollHeight
  }, [text])

  const transfer = async () => {
    if (!runId) return
    setBusy(true)
    setError('')
    try {
      const { task } = await backgroundTool(conversationId, runId, callId)
      useAppStore.getState().applyEvent({ type: 'background_task.updated', conversationId, timestamp: Date.now(), task })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const openLog = async () => {
    setError('')
    try {
      const response = await fetchToolLog(conversationId, callId)
      setLog(response.content + (response.truncated ? '\n[日志已达到 5MB 上限]' : ''))
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }

  // 折叠态仅保留中止/转后台这类需要被看见的状态，其余收口到摘要行
  if (collapsed && !isBashAttentionResult(completion)) return null

  const hasActions = (!completion && Boolean(runId))
    || result?.aborted === true
    || result?.backgrounded === true
    || Boolean(live || result?.logId)

  if (completion && !hasActions && !error && log === null) return null

  return <div className="space-y-1" onClick={(event) => event.stopPropagation()} onKeyDown={(event) => event.stopPropagation()}>
    {!completion && <pre ref={terminal} data-testid="live-tool-output"
      onScroll={() => { const element = terminal.current; if (element) follow.current = element.scrollHeight - element.scrollTop - element.clientHeight < 40 }}
      className="max-h-48 overflow-auto rounded-md border border-border/60 bg-muted/40 px-2.5 py-2 font-mono text-[11px] leading-relaxed whitespace-pre-wrap break-all">
      {text || '等待命令输出…'}
    </pre>}
    {hasActions && <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
      {result?.aborted === true && <span>{result.action === 'pause' ? '运行已暂停' : '已由用户中止'}</span>}
      {result?.backgrounded === true && <span>已转后台运行</span>}
      {!completion && runId && <Button size="xs" variant="outline" disabled={busy} onClick={() => void transfer()}>转后台运行</Button>}
      {(live || result?.logId) && <Button size="xs" variant="ghost" onClick={() => void openLog()}>查看完整日志</Button>}
    </div>}
    {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
    <Dialog open={log !== null} onOpenChange={(open) => { if (!open) setLog(null) }}>
      <DialogContent className="sm:max-w-3xl">
        <DialogHeader><DialogTitle>命令日志</DialogTitle><DialogDescription>保留最多 5MB 输出。</DialogDescription></DialogHeader>
        <pre className="max-h-[65vh] overflow-auto whitespace-pre-wrap break-all font-mono text-xs">{log}</pre>
      </DialogContent>
    </Dialog>
  </div>
}
