'use client'

import { ArrowDown, ArrowUp, ChevronDown, Shield, SlidersHorizontal, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useTheme } from 'next-themes'
import dynamic from 'next/dynamic'
import { useShallow } from 'zustand/react/shallow'
import { z } from 'zod'

import { buildDiffStyles } from '@/components/diff-viewer-styles'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuRadioGroup, DropdownMenuRadioItem,
  DropdownMenuSeparator, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import type { ConversationWithMeta } from '@/db/schema'
import { abortRun, fetchRuntimeSnapshot, fetchToolGrants, resolveToolApproval, resumeRun, reviseDispatchPlan, revokeToolGrant, updateQueueItem, updateRunPolicy } from '@/lib/api'
import type { ApprovalMode, GuardrailKind, PendingToolApproval, QueuedRunInput, ToolApprovalGrant } from '@/shared/types'
import { useAppStore } from '@/stores/app-store'

const Diff = dynamic(() => import('react-diff-viewer-continued'), { ssr: false })
const toolArgsSchema = z.record(z.string(), z.unknown())
export const APPROVAL_MODES: Record<ApprovalMode, { label: string; shortLabel: string; detail: string }> = {
  ask: { label: '逐项询问 / Ask', shortLabel: 'Ask', detail: '受控操作先由你批准，也可记住本会话授权。' },
  auto: { label: '自动评审 / Auto', shortLabel: 'Auto', detail: '低风险操作可自动通过，其余交给你确认。' },
  full: { label: '完全访问 / Full', shortLabel: 'Full', detail: '普通受控操作直接执行，关键命令仍需人工批准。' },
}
export const GUARDRAIL_LABELS: Record<GuardrailKind, string> = {
  loop_warn: '工具反复返回相同结果，已提醒 Agent 调整做法。',
  loop_capped: '重复工具调用达到上限，Agent 正在收尾。',
  budget_warn: '本次运行已使用 80% 的 Token 预算。',
  budget_capped: 'Token 预算已用完，Agent 正在收尾。',
  dangling_repaired: '已修复中断的工具调用记录。',
  bot_memory_warning: '本轮未加载记忆。',
  bot_memory_omitted: '受上下文预算限制，本轮省略了部分长期记忆。',
  bot_memory_revoked: 'Bot 长期记忆或读取授权已变更，运行已暂停，请重新发起。',
}

export function RuntimePolicyDialog({
  conversation,
  open,
  onOpenChange,
}: {
  conversation: ConversationWithMeta
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const upsert = useAppStore((s) => s.upsertConversation)
  const [grants, setGrants] = useState<ToolApprovalGrant[]>([])
  const [budget, setBudget] = useState(() => String(conversation.runTokenBudget ?? ''))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const id = conversation.id

  useEffect(() => {
    if (!open) return
    let live = true
    fetchToolGrants(id).then((list) => { if (live) setGrants(list) })
      .catch((err: Error) => { if (live) setError(err.message) })
    return () => { live = false }
  }, [id, open])

  const saveBudget = async () => {
    setBusy(true)
    setError('')
    try {
      upsert(await updateRunPolicy(id, { runTokenBudget: budget ? Number(budget) : null }))
    } catch (err) {
      setError(String(err))
    } finally {
      setBusy(false)
    }
  }

  const revoke = async (grantId: string) => {
    setBusy(true)
    setError('')
    try {
      await revokeToolGrant(id, grantId)
      setGrants((previous) => previous.filter((grant) => grantId !== 'all' && grant.id !== grantId))
    } catch (err) {
      setError(String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>工具权限</DialogTitle>
          <DialogDescription>管理本会话记住的工具授权和单次运行预算。</DialogDescription>
        </DialogHeader>
        <div className="flex items-end gap-2">
          <label className="grid flex-1 gap-1 text-sm">
            Token 预算
            <Input type="number" min={1} value={budget} placeholder="使用全局预算" onChange={(event) => setBudget(event.target.value)} />
          </label>
          <Button variant="outline" disabled={busy || (budget !== '' && (!Number.isSafeInteger(Number(budget)) || Number(budget) < 1))}
            onClick={() => void saveBudget()}>保存预算</Button>
        </div>
        <ul className="max-h-64 space-y-2 overflow-auto">
          {grants.map((grant) => (
            <li key={grant.id} className="flex items-center justify-between gap-2 rounded-md border p-2 text-sm">
              <span className="min-w-0 break-all">{grant.toolName} · {grant.label}</span>
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => void revoke(grant.id)}>撤销</Button>
            </li>
          ))}
        </ul>
        {grants.length ? <Button variant="outline" disabled={busy} onClick={() => void revoke('all')}>撤销全部授权</Button>
          : <p className="text-sm text-muted-foreground">没有已记住的工具授权。</p>}
        {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
      </DialogContent>
    </Dialog>
  )
}

export function RuntimePolicyControls({ conversation }: { conversation: ConversationWithMeta }) {
  const mode = conversation.approvalMode ?? (conversation.fsWriteApprovalMode === 'auto' ? 'full' : 'ask')
  const upsert = useAppStore((s) => s.upsertConversation)
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const id = conversation.id

  const savePolicy = async (patch: { approvalMode?: ApprovalMode; runTokenBudget?: number | null }) => {
    setBusy(true)
    setError('')
    try {
      upsert(await updateRunPolicy(id, patch))
    } catch (err) {
      setError(String(err))
    } finally {
      setBusy(false)
    }
  }

  const revokeAll = async () => {
    setBusy(true)
    setError('')
    try {
      await revokeToolGrant(id, 'all')
    } catch (err) {
      setError(String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger disabled={busy}
          render={<Button type="button" variant="ghost" size="sm" aria-label="工具审批模式" className={mode === 'full' ? 'text-destructive' : ''} />}>
          <Shield className="size-4" />
          {APPROVAL_MODES[mode].label}
          <ChevronDown className="size-3 text-muted-foreground" />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-80">
          <DropdownMenuRadioGroup value={mode} onValueChange={(value) => void savePolicy({ approvalMode: value as ApprovalMode })}>
            {(Object.keys(APPROVAL_MODES) as ApprovalMode[]).map((choice) => (
              <DropdownMenuRadioItem key={choice} value={choice} closeOnClick className="min-h-12">
                <span className="grid gap-0.5">
                  <span className={choice === 'full' ? 'text-destructive' : ''}>{APPROVAL_MODES[choice].label}</span>
                  <span className="text-xs text-muted-foreground">{APPROVAL_MODES[choice].detail}</span>
                </span>
              </DropdownMenuRadioItem>
            ))}
          </DropdownMenuRadioGroup>
          <DropdownMenuSeparator />
          <DropdownMenuItem onClick={() => void revokeAll()}>撤销本会话授权</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <Button size="icon-sm" variant="ghost" aria-label="工具权限" title="工具权限" onClick={() => {
        setError('')
        setOpen(true)
      }}>
        <SlidersHorizontal className="size-4" />
      </Button>
      {!open && error && <span role="alert" className="text-xs text-destructive">{error}</span>}
      {open && <RuntimePolicyDialog key={`${id}-${conversation.runTokenBudget ?? ''}`} conversation={conversation} open={open} onOpenChange={setOpen} />}
    </>
  )
}

export function RuntimeNotices({ conversationId }: { conversationId: string }) {
  const liveNotices = useAppStore(useShallow((s) => s.guardrailsByConv[conversationId] ?? []))
  const caps = useAppStore(useShallow((s) => Object.values(s.runsByConv[conversationId] ?? {}).filter(
    (run) => !run.parentRunId && (run.stopReason === 'loop_capped' || run.stopReason === 'budget_capped'),
  )))
  const notices = [...liveNotices]
  for (const run of caps) {
    const kind = run.stopReason
    if ((kind === 'loop_capped' || kind === 'budget_capped') && !notices.some((notice) => notice.runId === run.id && notice.kind === kind)) {
      notices.push({ runId: run.id, kind })
    }
  }
  const approvals = useAppStore(useShallow((s) => s.runtimeApprovalsByConv[conversationId] ?? []))
  if (!notices.length && !approvals.length) return null
  return (
    <div className="max-h-[40vh] shrink-0 space-y-2 overflow-auto border-t px-3 py-2">
      {notices.map(({ runId, kind, detail }) => (
        <p role="status" className="text-xs text-amber-800 dark:text-amber-300" key={`${runId}-${kind}`}>
          {(kind === 'bot_memory_warning' || kind === 'bot_memory_omitted') && detail ? detail : GUARDRAIL_LABELS[kind]}
        </p>
      ))}
      {approvals.map((approval) => <ToolApprovalCard key={approval.id} approval={approval} />)}
    </div>
  )
}

function ToolApprovalCard({ approval }: { approval: PendingToolApproval }) {
  const [open, setOpen] = useState(false)
  const initialArgs = JSON.stringify(approval.args, null, 2)
  const [args, setArgs] = useState(initialArgs)
  const [remember, setRemember] = useState(false)
  const [reason, setReason] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const { resolvedTheme } = useTheme()
  const dark = resolvedTheme === 'dark'
  const content = typeof approval.args.content === 'string' ? approval.args.content : ''

  const resolve = async (action: 'approve' | 'reject' | 'revise', useEdits: boolean) => {
    setBusy(true)
    setError('')
    try {
      if (action === 'revise') {
        await reviseDispatchPlan(approval.conversationId, approval.id, reason.trim())
        return
      }
      let editedArgs: Record<string, unknown> | undefined
      if (action === 'approve' && useEdits && approval.allowEdits !== false && args !== initialArgs) {
        const parsed = toolArgsSchema.safeParse(JSON.parse(args))
        if (!parsed.success) throw new Error('参数必须是 JSON 对象。')
        editedArgs = parsed.data
      }
      await resolveToolApproval(approval, {
        action, editedArgs, rememberScope: action === 'approve' && remember ? 'exact' : undefined,
        reason: action === 'reject' ? reason.trim() || undefined : undefined,
      })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="grid gap-2 rounded-md border border-amber-500/40 bg-amber-500/5 p-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="mr-auto min-w-0 truncate text-sm font-medium">待审批 · {approval.toolName} · {approval.label}</span>
        {(approval.mandatory || approval.risk) && (
          <span className="text-xs text-amber-800 dark:text-amber-300">
            {approval.mandatory ? '要求人工批准的命令' : approval.reviewDenied ? '评审建议拒绝' : `风险 ${approval.risk}`}
          </span>
        )}
        <Button size="sm" variant="outline" onClick={() => setOpen(true)}>{approval.allowEdits === false ? '详情' : '详情与编辑'}</Button>
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => void resolve('reject', false)}>拒绝</Button>
        <Button size="sm" disabled={busy} onClick={() => void resolve('approve', false)}>批准</Button>
      </div>
      {!open && error && <p role="alert" className="text-xs text-destructive">{error}</p>}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[90vh] overflow-auto sm:max-w-3xl">
          <DialogHeader>
            <DialogTitle>{approval.toolName}</DialogTitle>
            <DialogDescription className="break-all">{approval.label}</DialogDescription>
          </DialogHeader>
          {approval.toolName === 'fs_write' && (
            <div className="max-h-52 overflow-auto rounded border">
              <Diff oldValue={approval.preview.oldContent ?? ''} newValue={content.slice(0, 50_000)} splitView
                leftTitle="当前内容" rightTitle="拟写入内容" useDarkTheme={dark} styles={buildDiffStyles(dark)} />
            </div>
          )}
          <label className="grid gap-1 text-sm">
            工具参数（JSON）
            <Textarea className="max-h-64 min-h-28 font-mono text-xs" value={args} readOnly={approval.allowEdits === false}
              onChange={(event) => setArgs(event.target.value)} />
          </label>
          {!approval.mandatory && (
            <label className="flex items-center gap-2 text-sm">
              <Checkbox checked={remember} onCheckedChange={setRemember} />
              记住本会话的这项操作
            </label>
          )}
          <Input aria-label="拒绝或修改原因" placeholder="拒绝或修改原因（可选）" value={reason} maxLength={2000} onChange={(event) => setReason(event.target.value)} />
          <div className="flex flex-wrap justify-end gap-2">
            {approval.toolName === 'delegate_task' && <Button variant="outline" disabled={busy || !reason.trim()} onClick={() => void resolve('revise', false)}>要求修改</Button>}
            <Button variant="ghost" disabled={busy} onClick={() => void resolve('reject', false)}>拒绝</Button>
            <Button disabled={busy} onClick={() => void resolve('approve', true)}>{args === initialArgs ? '批准' : '保存参数并批准'}</Button>
          </div>
          {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
        </DialogContent>
      </Dialog>
    </section>
  )
}

export function RuntimeQueue({ conversationId, restore, restored }: {
  conversationId: string
  restore: (items: QueuedRunInput[]) => Promise<void>
  restored: string[]
}) {
  const items = useAppStore(useShallow((s) => (s.runtimeQueueByConv[conversationId] ?? []).filter((item) => !restored.includes(item.id))))
  const runs = useAppStore(useShallow((s) => Object.values(s.runsByConv[conversationId] ?? {}).filter(
    (run) => run.resumable || run.state === 'sleeping' || run.state === 'waiting_signal',
  )))
  const [editing, setEditing] = useState<{ id: string; text: string } | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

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

  return (items.length > 0 || runs.length > 0) && (
    <section aria-label="运行队列" className="mb-2 max-h-52 space-y-1 overflow-auto rounded border p-2 text-xs">
      {runs.map((run) => (
        <div key={run.id} className="flex items-center justify-between gap-2">
          <span>{run.state === 'paused' ? '⏸ 运行已暂停' : run.state === 'sleeping' ? '等待重试' : run.state === 'waiting_signal' ? '等待输入或委派结果' : '运行已中断'}</span>
          <div className="flex gap-1">
            {run.resumable && <Button size="xs" variant="outline" disabled={busy} onClick={() => void apply(() => resumeRun(conversationId, run.id))}>{run.state === 'paused' ? '继续执行' : '继续运行'}</Button>}
            {run.state === 'paused' && <Button size="xs" variant="ghost" disabled={busy} onClick={() => void apply(() => abortRun(run.id))}>彻底结束</Button>}
          </div>
        </div>
      ))}
      {items.map((item) => (
        <div key={item.id} className="flex flex-wrap items-center gap-1 rounded bg-muted/40 p-1"
          draggable={!busy && editing?.id !== item.id && item.status === 'queued'}
          onDragStart={(event) => {
            event.dataTransfer.setData('application/x-agenthub-queue-item', item.id)
            event.dataTransfer.effectAllowed = 'move'
          }}
          onDragOver={(event) => {
            if (item.status === 'queued' && event.dataTransfer.types.includes('application/x-agenthub-queue-item')) event.preventDefault()
          }}
          onDrop={(event) => {
            const id = event.dataTransfer.getData('application/x-agenthub-queue-item')
            const source = items.find((entry) => entry.id === id && entry.runId === item.runId)
            if (!source || source.id === item.id) return
            event.preventDefault()
            void apply(() => updateQueueItem(source, { beforeId: item.id }))
          }}
        >
          <span className="shrink-0">{item.mode === 'steer' ? '插话' : '排队'}{item.status === 'paused' ? ' · 暂停' : item.status === 'returned' ? ' · 草稿' : ''}</span>
          {editing?.id === item.id ? (
            <>
              <Input className="h-7 min-w-40 flex-1 text-xs" aria-label="编辑排队消息" value={editing.text}
                onChange={(event) => setEditing({ id: item.id, text: event.target.value })} />
              <Button size="xs" disabled={busy || !editing.text.trim()} onClick={() => void apply(() => updateQueueItem(item, { content: editing.text }))}>保存</Button>
            </>
          ) : (
            <>
              <span className="min-w-20 flex-1 truncate" title={item.content}>{item.content || `${item.attachmentIds.length} 个附件`}</span>
              {item.status === 'queued' && <>
                <Button size="icon-xs" variant="ghost" aria-label="向上移动" disabled={busy} onClick={() => void apply(() => updateQueueItem(item, { action: 'up' }))}><ArrowUp /></Button>
                <Button size="icon-xs" variant="ghost" aria-label="向下移动" disabled={busy} onClick={() => void apply(() => updateQueueItem(item, { action: 'down' }))}><ArrowDown /></Button>
              </>}
              {item.status === 'paused' && item.mode === 'follow_up' &&
                <Button size="xs" variant="ghost" disabled={busy} onClick={() => void apply(() => resumeRun(conversationId, item.runId))}>继续队列</Button>}
              {item.status !== 'queued' && <Button size="xs" variant="ghost" disabled={busy} onClick={() => void apply(() => restore([item]))}>取回草稿</Button>}
              <Button size="xs" variant="ghost" disabled={busy} onClick={() => setEditing({ id: item.id, text: item.content })}>编辑</Button>
              <Button size="icon-xs" variant="ghost" aria-label="取消排队项" disabled={busy} onClick={() => void apply(() => updateQueueItem(item, { action: 'cancel' }))}><X /></Button>
            </>
          )}
        </div>
      ))}
      {error && <p role="alert" className="text-destructive">{error}</p>}
    </section>
  )
}
