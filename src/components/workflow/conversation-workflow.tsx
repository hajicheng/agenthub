'use client'

import { Workflow } from 'lucide-react'
import { useState } from 'react'

import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog'
import type { ConversationWithMeta } from '@/db/schema'
import { fetchConversations } from '@/lib/api'
import type { WorkflowDocument } from '@/lib/workflow-model'
import { launchConversationWorkflow, listWorkflows, workflowRequest } from '@/lib/ws/workflow-ws-service'
import { useAppStore } from '@/stores/app-store'

export function ConversationWorkflow({ conversation }: { conversation: ConversationWithMeta }) {
  const [workflows, setWorkflows] = useState<WorkflowDocument[]>([])
  const [id, setId] = useState('')
  const [input, setInput] = useState('')
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const updateConversations = useAppStore((s) => s.setConversations)
  const active = useAppStore((s) => Object.values(s.workflowRuns).some((run) => run.conversationId === conversation.id
    && ['queued', 'running', 'waiting_approval'].includes(run.status)))

  async function act(action: 'load' | 'bind' | 'run') {
    setBusy(true)
    setError('')
    setStatus('')
    try {
      if (action === 'load') {
        setId(conversation.workflowId ?? '')
        setWorkflows(await listWorkflows())
      } else if (action === 'bind') {
        await workflowRequest(`/api/conversations/${encodeURIComponent(conversation.id)}/workflow`,
          { method: 'PUT', body: JSON.stringify({ workflowId: id || null }) })
        updateConversations(await fetchConversations())
        setStatus(id ? '已绑定默认工作流' : '已解除绑定')
      } else {
        await launchConversationWorkflow(id, conversation.id, input)
        setStatus('已启动工作流，进度可在编排画布查看')
        setInput('')
      }
    } catch (error) {
      setError(error instanceof Error ? error.message : String(error))
    } finally {
      setBusy(false)
    }
  }

  return <Dialog onOpenChange={(open) => { if (open) void act('load') }}>
    <DialogTrigger render={<Button size="icon-sm" variant="ghost" title="运行工作流" aria-label="运行工作流" />}>
      <Workflow className={active ? 'size-4 text-primary' : 'size-4'} />
    </DialogTrigger>
    <DialogContent>
      <DialogHeader><DialogTitle>运行工作流</DialogTitle></DialogHeader>
      <label className="grid gap-1 text-sm">工作流<select className="rounded border p-2" value={id} onChange={(e) => setId(e.target.value)}>
        <option value="">无默认工作流</option>
        {workflows.map((workflow) => <option key={workflow.id} value={workflow.id}>{workflow.name}</option>)}
      </select></label>
      <label className="grid gap-1 text-sm">输入<textarea className="rounded border p-2" value={input} onChange={(e) => setInput(e.target.value)} /></label>
      <div className="flex gap-2">
        <Button disabled={busy || !id} onClick={() => void act('run')}>开始运行</Button>
        <Button disabled={busy} variant="outline" onClick={() => void act('bind')}>{id ? '绑定为默认' : '解除绑定'}</Button>
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {status && <p role="status" className="text-sm text-muted-foreground">{status}</p>}
    </DialogContent>
  </Dialog>
}
