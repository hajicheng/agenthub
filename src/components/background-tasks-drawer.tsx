'use client'

import { ListTodo } from 'lucide-react'
import { useEffect, useState } from 'react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { cancelBackgroundTask, fetchBackgroundTaskLog, fetchBackgroundTasks } from '@/lib/api'
import type { BackgroundTaskRecord } from '@/shared/types'
import { useAppStore } from '@/stores/app-store'

const labels: Record<BackgroundTaskRecord['status'], string> = {
  running: '运行中', input_required: '等待输入', completed: '已完成', failed: '失败', cancelled: '已取消',
}
const isActive = (task: BackgroundTaskRecord) => task.status === 'running' || task.status === 'input_required'

export function BackgroundTasksDrawer({ conversationId }: { conversationId: string }) {
  const tasks = useAppStore((s) => s.backgroundTasksByConv[conversationId])
  const [open, setOpen] = useState(false)
  const [error, setError] = useState('')
  const active = (tasks ?? []).filter(isActive)

  useEffect(() => {
    let live = true
    fetchBackgroundTasks(conversationId).then(({ tasks: records }) => {
      if (!live) return
      for (const task of records) useAppStore.getState().applyEvent({ type: 'background_task.updated', conversationId, timestamp: Date.now(), task })
    }).catch((err: Error) => { if (live) setError(err.message) })
    return () => { live = false }
  }, [conversationId])

  if (!tasks?.length && !open) return null

  return <>
    <Button size="sm" variant="ghost" onClick={() => setOpen(true)} aria-label="后台任务" className="h-8 gap-1.5 rounded-full px-2.5 text-xs">
      <ListTodo className="size-3.5" /><span className="hidden sm:inline">后台任务</span>
      {active.length > 0 && (
        <Badge variant="secondary" className="h-4 min-w-4 px-1 text-[10px] tabular-nums">
          {active.length}
        </Badge>
      )}
    </Button>
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent className="inset-y-0 right-0 left-auto h-dvh w-full max-w-lg translate-x-0 translate-y-0 rounded-none sm:max-w-lg">
        <DialogHeader><DialogTitle>后台任务</DialogTitle><DialogDescription>独立查看日志或取消任务，聊天可继续使用。</DialogDescription></DialogHeader>
        <div className="min-h-0 space-y-4 overflow-auto">
          {(['active', 'recent'] as const).map((group) => <section key={group} className="space-y-2">
            <h3 className="text-sm font-medium">{group === 'active' ? '运行中' : '最近完成'}</h3>
            {(tasks ?? []).filter((task) => isActive(task) === (group === 'active')).map((task) => <TaskCard key={task.id} task={task} />)}
          </section>)}
          {!tasks?.length && <p className="text-sm text-muted-foreground">暂无后台任务。</p>}
          {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
        </div>
      </DialogContent>
    </Dialog>
  </>
}

function TaskCard({ task }: { task: BackgroundTaskRecord }) {
  const [log, setLog] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [now, setNow] = useState(task.updatedAt)
  const active = isActive(task)
  const showingLog = log !== null

  useEffect(() => {
    if (!active) return
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [active])

  useEffect(() => {
    if (!showingLog) return
    let live = true
    const refresh = () => fetchBackgroundTaskLog(task.conversationId, task.id)
      .then((response) => { if (live) setLog(response.content.slice(-32768) + (response.truncated ? '\n[日志已达上限]' : '')) })
      .catch((err: Error) => { if (live) setError(err.message) })
    void refresh()
    const timer = active ? setInterval(() => void refresh(), 1000) : undefined
    return () => { live = false; if (timer) clearInterval(timer) }
  }, [task.conversationId, task.id, active, showingLog])

  const cancel = async () => {
    setBusy(true)
    setError('')
    try {
      const result = await cancelBackgroundTask(task.conversationId, task.id)
      useAppStore.getState().applyEvent({ type: 'background_task.updated', conversationId: task.conversationId, timestamp: Date.now(), task: result.task })
    } catch (err) { setError(err instanceof Error ? err.message : String(err)) }
    finally { setBusy(false) }
  }

  return <article className="space-y-2 rounded-md border p-3">
    <p className="break-all text-sm font-medium">{task.title}</p>
    <p className="text-xs text-muted-foreground">{labels[task.status]} · {Math.max(0, Math.round(((task.finishedAt ?? now) - task.createdAt) / 1000))} 秒</p>
    <div className="flex gap-2">
      <Button size="xs" variant="outline" onClick={() => setLog(log === null ? '' : null)}>{showingLog ? '收起日志' : '查看日志'}</Button>
      {active && <Button size="xs" variant="destructive" disabled={busy || task.cancelRequestedAt !== null} onClick={() => void cancel()}>{busy ? '正在取消…' : '取消任务'}</Button>}
    </div>
    {showingLog && <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-all font-mono text-xs">{log || '暂无输出'}</pre>}
    {(error || task.error) && <p role="alert" className="text-xs text-destructive">{error || task.error}</p>}
  </article>
}
