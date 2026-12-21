'use client'

import { Workflow } from 'lucide-react'
import { useEffect, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog'
import type { ConversationWithMeta } from '@/db/schema'
import { fetchConversations } from '@/lib/api'
import { cn } from '@/lib/utils'
import type { WorkflowDocument } from '@/lib/workflow-model'
import { launchConversationWorkflow, listWorkflows, workflowRequest } from '@/lib/ws/workflow-ws-service'
import { useAppStore } from '@/stores/app-store'
import { useWorkflowStore } from '@/stores/workflow-store'

export function ConversationWorkflow({ conversation, onBinding }: {
  conversation: ConversationWithMeta
  onBinding?: (binding: { id: string; name: string }) => void
}) {
  const [open, setOpen] = useState(false)
  const [workflows, setWorkflows] = useState<WorkflowDocument[]>([])
  const [id, setId] = useState('')
  const [input, setInput] = useState('')
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const [loadError, setLoadError] = useState('')
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const { id: conversationId, workflowId } = conversation
  const openCanvas = useWorkflowStore((s) => s.openConversationWorkflow)
  const duplicateWorkflow = useWorkflowStore((s) => s.duplicateWorkflow)
  const cachedWorkflow = useWorkflowStore((s) => workflowId ? s.workflows[workflowId] : undefined)
  const active = useAppStore((s) => Object.values(s.workflowRuns).some((run) => run.conversationId === conversationId
    && ['queued', 'running', 'waiting_approval'].includes(run.status)))
  const reuseCount = useAppStore((s) => workflowId
    ? Object.values(s.conversations).filter((item) => item.workflowId === workflowId).length : 0)

  useEffect(() => {
    if (!workflowId && !open) return
    let current = true
    void listWorkflows().then((items) => {
      if (!current) return
      setWorkflows(items)
      if (conversation.isBot && workflowId) {
        // A published copy and its nested graphs may postdate the canvas cache.
        useWorkflowStore.setState((state) => {
          if (!state.hydrated || state.workflows[workflowId]) return state
          const missing = items.filter((item) => !state.workflows[item.id])
          return { workflows: { ...state.workflows, ...Object.fromEntries(missing.map((item) => [item.id, item])) } }
        })
      }
      setLoadError('')
    }).catch((cause) => {
      if (current) setLoadError(cause instanceof Error ? cause.message : String(cause))
    }).finally(() => {
      if (current) setLoading(false)
    })
    return () => { current = false }
  }, [conversation.isBot, open, workflowId])

  const bound = workflows.find((item) => item.id === workflowId)
  const boundName = bound?.name ?? cachedWorkflow?.name
  useEffect(() => {
    if (workflowId && boundName) onBinding?.({ id: workflowId, name: boundName })
  }, [workflowId, boundName, onBinding])
  const isDefault = bound?.isDefault ?? cachedWorkflow?.isDefault
  const editHint = isDefault ? '全局默认编排，修改会影响引用它的会话。'
    : reuseCount > 1 ? `${reuseCount} 个会话正在复用此编排，修改会同步生效。`
      : '可复制后为当前会话单独调整。'

  async function act(action: 'bind' | 'run' | 'canvas' | 'copy') {
    setBusy(true)
    setError('')
    setStatus('')
    try {
      const store = useAppStore.getState()
      if (action === 'bind') {
        await workflowRequest(`/api/conversations/${encodeURIComponent(conversationId)}/workflow`,
          { method: 'PUT', body: JSON.stringify({ workflowId: id || null }) })
        store.setConversations(await fetchConversations())
        setStatus(id ? '已绑定工作流' : '已解除绑定')
      } else if (action === 'run') {
        await launchConversationWorkflow(id, conversationId, input)
        setStatus('已启动工作流，进度可在编排画布查看。')
        setInput('')
      } else if (workflowId) {
        await openCanvas(workflowId, conversationId)
        if (action === 'copy') {
          const copy = await duplicateWorkflow(workflowId, conversationId)
          const updated = useAppStore.getState().conversations[conversationId]
          if (updated?.workflowId === workflowId) store.upsertConversation({ ...updated, workflowId: copy.id })
        }
        setOpen(false)
        store.setSidebarMode('orchestration')
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }

  return <Dialog open={open} onOpenChange={(next) => {
    setOpen(next)
    if (next) {
      setId(workflowId ?? '')
      setError('')
      setStatus('')
      setLoading(true)
    }
  }}>
    <DialogTrigger render={<Button size={workflowId ? 'sm' : 'icon-sm'} variant="ghost"
      title={boundName ? `运行工作流 · ${boundName}` : '运行工作流'}
      aria-label={boundName ? `运行工作流 · ${boundName}` : '运行工作流'} />}>
      <Workflow className={cn('size-4 shrink-0', active && 'text-primary')} />
      {workflowId && <span className="hidden max-w-32 truncate sm:inline">{boundName ?? '关联编排'}</span>}
    </DialogTrigger>
    <DialogContent>
      <DialogHeader>
        <DialogTitle>{boundName ?? '运行工作流'}</DialogTitle>
        {workflowId && <DialogDescription>{editHint}</DialogDescription>}
      </DialogHeader>
      {workflowId && <div className="flex flex-wrap gap-2">
        <Button variant="outline" size="sm" disabled={busy} onClick={() => void act('canvas')}>打开画布</Button>
        <Button variant="outline" size="sm" disabled={busy} onClick={() => void act('copy')}>复制为本会话副本</Button>
      </div>}
      <label className="grid gap-1 text-sm">工作流<select className="rounded border bg-background p-2"
        value={id} disabled={loading || busy} onChange={(e) => setId(e.target.value)}>
        <option value="">不使用编排</option>
        {workflowId && !bound && <option value={workflowId}>{boundName ?? '关联编排'}</option>}
        {workflows.map((workflow) => <option key={workflow.id} value={workflow.id}>{workflow.name}</option>)}
      </select></label>
      <label className="grid gap-1 text-sm">输入<textarea className="rounded border p-2" value={input} onChange={(e) => setInput(e.target.value)} /></label>
      <div className="flex flex-wrap gap-2">
        <Button disabled={busy || !id} onClick={() => void act('run')}>开始运行</Button>
        <Button disabled={busy || loading || (id || null) === (workflowId ?? null)}
          variant="outline" onClick={() => void act('bind')}>{id ? '绑定到此会话' : '解除绑定'}</Button>
      </div>
      {(error || loadError) && <p role="alert" className="text-sm text-destructive">{error || loadError}</p>}
      {status && <p role="status" className="text-sm text-muted-foreground">{status}</p>}
    </DialogContent>
  </Dialog>
}
