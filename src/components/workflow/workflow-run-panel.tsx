'use client'

import { nanoid } from 'nanoid'
import { useMemo, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog'
import { fetchConversations } from '@/lib/api'
import type { WorkflowSnapshot } from '@/lib/ws/workflow-ws-service'
import { useAppStore } from '@/stores/app-store'
import { useWorkflowStore } from '@/stores/workflow-store'

import { formatStats } from './workflow-stats'

export const statusLabel: Record<string, string> = {
  queued: '排队中', running: '运行中', waiting_approval: '等待审批', paused: '已暂停', completed: '已完成',
  failed: '失败', cancelled: '已取消', interrupted: '已中断', pending: '待运行', skipped: '已跳过', stale: '上游已更新',
}

export function ApprovalRequest({ approval }: { approval: WorkflowSnapshot['approvals'][number] }) {
  const command = useWorkflowStore((s) => s.workflowCommand)
  const [answers, setAnswers] = useState<Record<string, string[]>>({})
  const [notes, setNotes] = useState<Record<string, string>>({})
  const [gateNote, setGateNote] = useState('')
  const [edited, setEdited] = useState('')
  const [error, setError] = useState('')
  const [working, setWorking] = useState(false)
  const isHumanGate = approval.kind === 'human_gate'

  async function respond(decision: string) {
    setWorking(true)
    setError('')
    try {
      const payload = Object.fromEntries((approval.questions ?? []).map(({ question }) => [question,
        { selectedLabels: answers[question] ?? [], freeformNote: notes[question] || null }]))
      await command('approval.respond', { approvalId: approval.id, idempotencyKey: nanoid(), decision,
        ...(decision === 'answer' ? { answers: payload } : {}),
        ...(isHumanGate && gateNote.trim() ? { note: gateNote.trim() } : {}),
        ...(decision === 'approve' && edited.trim() ? { editedArgs: JSON.parse(edited) } : {}) })
    } catch (error) {
      setError(error instanceof Error ? error.message : String(error))
    } finally {
      setWorking(false)
    }
  }

  return <section className="grid gap-2 rounded-lg border p-3 text-sm">
    <strong>{approval.toolName ?? (isHumanGate ? `人工决策 · ${approval.title ?? ''}` : 'Agent 提问')}</strong>
    {isHumanGate && approval.contextPreview && (
      <pre className="max-h-28 overflow-auto whitespace-pre-wrap rounded bg-muted p-2 text-xs">
        {approval.contextPreview}
      </pre>
    )}
    {approval.questions?.map(({ question, multiSelect, options }) => {
      const single = isHumanGate && multiSelect === false && approval.multiSelect === false
      return <fieldset key={question} className="grid gap-1">
        <legend className="font-medium">{question}</legend>
        {options.map(({ label }) => <label key={label} className="flex items-center gap-2">
          <input type={single ? 'radio' : 'checkbox'} name={single ? `${approval.id}:${question}` : undefined}
            checked={answers[question]?.includes(label) ?? false} onChange={(event) => {
              setAnswers((values) => {
                if (single) return { ...values, [question]: event.target.checked ? [label] : [] }
                const previous = values[question] ?? []
                return { ...values, [question]: event.target.checked ? [...previous, label] : previous.filter((item) => item !== label) }
              })
            }} />{label}
        </label>)}
        <input aria-label="补充说明" value={notes[question] ?? ''} onChange={(event) => setNotes((values) => ({ ...values, [question]: event.target.value }))}
          className="rounded border px-2 py-1" placeholder="补充说明" />
      </fieldset>
    })}
    {!isHumanGate && approval.toolName && approval.args !== undefined && <pre className="max-h-36 overflow-auto whitespace-pre-wrap rounded bg-muted p-2">
      {JSON.stringify(approval.args, null, 2)}
    </pre>}
    {isHumanGate && !approval.questions && (
      <>
        {approval.prompt && <p className="text-muted-foreground">{approval.prompt}</p>}
        <input aria-label="审批备注" value={gateNote} onChange={(e) => setGateNote(e.target.value)}
          placeholder="可选审批备注" className="rounded border px-2 py-1" />
      </>
    )}
    {approval.toolName && approval.allowEdits !== false && <textarea aria-label="编辑工具参数" value={edited}
      onChange={(e) => setEdited(e.target.value)} placeholder="可选，替换参数 JSON" className="rounded border px-2 py-1" />}
    <div className="flex gap-2">
      {approval.questions ? <Button size="sm" disabled={working} onClick={() => void respond('answer')}>提交回答</Button> : <>
        <Button size="sm" disabled={working} onClick={() => void respond('approve')}>批准</Button>
        <Button size="sm" disabled={working} variant="outline" onClick={() => void respond('reject')}>拒绝</Button>
      </>}
    </div>
    {error && <p role="alert" className="text-destructive">{error}</p>}
  </section>
}

export function WorkflowRunPanel({ contextConversationId }: { contextConversationId?: string | null }) {
  const runtime = useWorkflowStore((s) => s.runtime)
  const connection = useWorkflowStore((s) => s.syncState)
  const command = useWorkflowStore((s) => s.workflowCommand)
  const selectRun = useWorkflowStore((s) => s.selectRun)
  const conversations = useAppStore((s) => s.conversations)
  const hydrateChat = useAppStore((s) => s.setActiveConversation)
  const setConversations = useAppStore((s) => s.setConversations)
  const setMode = useAppStore((s) => s.setSidebarMode)
  const [open, setOpen] = useState(false)
  const [text, setText] = useState('')
  const [inputJson, setInputJson] = useState('')
  const [conversationId, setConversationId] = useState(contextConversationId ?? '')
  const [workspacePath, setWorkspacePath] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const run = runtime?.activeRun
  const activeWorkflowId = useWorkflowStore((s) => s.activeWorkflowId)
  const workflows = useWorkflowStore((s) => s.workflows)
  const nodes = workflows[activeWorkflowId]?.nodes
  const agentOnly = !!nodes?.length && nodes.every((node) => node.data.kind === 'agent')
  const nodeTitles = useMemo(() => Object.fromEntries(
    (workflows[activeWorkflowId]?.nodes ?? []).map((n) => [n.id, n.data.title])), [workflows, activeWorkflowId])
  const running = !!run && ['queued', 'running', 'waiting_approval'].includes(run.status)
  const canResume = !!run && ['paused', 'interrupted', 'failed'].includes(run.status)

  async function send(action: string) {
    setBusy(true)
    setError('')
    try {
      if (action === 'launch') {
        const extra: unknown = inputJson.trim() ? JSON.parse(inputJson) : {}
        if (!extra || typeof extra !== 'object' || Array.isArray(extra)) throw new Error('结构化输入必须是 JSON 对象')
        await command('workflow.run', { idempotencyKey: nanoid(), input: { ...extra, text },
          ...(conversationId ? { conversationId } : workspacePath.trim() ? { workspacePath: workspacePath.trim() } : {}) })
      } else if (run) await command('run.control', { runId: run.runId, action })
    } catch (error) {
      setError(error instanceof Error ? error.message : String(error))
    } finally {
      setBusy(false)
    }
  }

  return <Dialog open={open} onOpenChange={setOpen}>
    <DialogTrigger render={<Button size="sm" variant="secondary" disabled={connection !== 'ready'} />}>
      {runtime?.approvals.length ? `运行与审批 (${runtime.approvals.length})` : run ? statusLabel[run.status] ?? run.status : '运行工作流'}
    </DialogTrigger>
    <DialogContent className="max-h-[85vh] overflow-y-auto">
      <DialogHeader><DialogTitle>工作流运行</DialogTitle></DialogHeader>
      <label className="grid gap-1 text-sm">输入<textarea value={text} onChange={(e) => setText(e.target.value)}
        className="min-h-20 rounded border p-2" /></label>
      {agentOnly && <details>
        <summary className="cursor-pointer text-sm text-muted-foreground">高级运行选项</summary>
        <div className="mt-2 grid gap-3">
          <RunOptions {...{ inputJson, setInputJson, conversationId, setConversationId, conversations, workspacePath, setWorkspacePath }} />
        </div>
      </details>}
      {!agentOnly && <RunOptions {...{ inputJson, setInputJson, conversationId, setConversationId, conversations, workspacePath, setWorkspacePath }} />}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" disabled={busy || !nodes?.length} onClick={() => void send('launch')}>{agentOnly ? '运行' : '新建运行'}</Button>
        {running && <Button size="sm" disabled={busy} variant="outline" onClick={() => void send('pause')}>暂停</Button>}
        {canResume && <Button size="sm" disabled={busy} variant="outline" onClick={() => void send('resume')}>恢复</Button>}
        {(running || run?.status === 'paused') && <Button size="sm" disabled={busy} variant="destructive" onClick={() => void send('cancel')}>停止</Button>}
        {run?.conversationId && <Button size="sm" variant="ghost" onClick={() => {
          void fetchConversations().then((items) => {
            setConversations(items)
            hydrateChat(run.conversationId)
            setMode(items.find(c => c.id === run.conversationId)?.isBot ? 'bots' : 'conversations')
          }).catch((error) => setError(String(error)))
        }}>查看执行会话</Button>}
      </div>
      {runtime && runtime.runs.length > 1 && <label className="grid gap-1 text-sm">运行记录<select value={run?.runId ?? ''}
        onChange={(e) => selectRun(e.target.value)} className="rounded border p-2">
        {runtime.runs.map((item, index) => <option key={item.runId} value={item.runId}>{runtime.runs.length - index} · {statusLabel[item.status] ?? item.status}</option>)}
      </select></label>}
      {(error || run?.error) && <p role="alert" className="text-sm text-destructive">{error || run?.error}</p>}
      {run?.stats && (run.stats.durationMs > 0 || Object.keys(run.stats.usage).length > 0) && (
        <section aria-label="运行统计" className="grid gap-1 rounded border p-2 text-xs">
          <div className="font-medium">运行统计 · {formatStats(run.stats.durationMs, run.stats.usage)}</div>
          {Object.entries(run.stats.nodes ?? {}).map(([id, item]) => (
            <div key={id} className="flex justify-between text-muted-foreground">
              <span>{nodeTitles[id] ?? id}</span><span>{formatStats(item.durationMs, item.usage)}</span>
            </div>
          ))}
        </section>
      )}
      {runtime?.approvals.map((approval) => <ApprovalRequest key={approval.id} approval={approval} />)}
    </DialogContent>
  </Dialog>
}


function RunOptions({ inputJson, setInputJson, conversationId, setConversationId, conversations, workspacePath, setWorkspacePath }: {
  inputJson: string
  setInputJson: (value: string) => void
  conversationId: string
  setConversationId: (value: string) => void
  conversations: Record<string, { id: string; title: string; archived: boolean }>
  workspacePath: string
  setWorkspacePath: (value: string) => void
}) {
  return <>
      <label className="grid gap-1 text-sm">结构化输入<textarea value={inputJson} onChange={(e) => setInputJson(e.target.value)}
        placeholder="可选 JSON 对象" className="rounded border p-2 font-mono" /></label>
      <label className="grid gap-1 text-sm">工作空间<select value={conversationId} onChange={(e) => setConversationId(e.target.value)} className="rounded border p-2">
        <option value="">独立运行</option>
        {Object.values(conversations).filter((c) => !c.archived).map((c) => <option key={c.id} value={c.id}>{c.title}</option>)}
      </select></label>
      {!conversationId && <label className="grid gap-1 text-sm">本地目录<input value={workspacePath} onChange={(e) => setWorkspacePath(e.target.value)}
        placeholder="留空使用沙箱" className="rounded border p-2" /></label>}
  </>
}
