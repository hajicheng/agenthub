'use client'

import {
  Check, ChevronLeft, ChevronRight, FilePenLine, FilePlus2, Loader2, ShieldAlert, Terminal, X,
} from 'lucide-react'
import dynamic from 'next/dynamic'
import { useTheme } from 'next-themes'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { useShallow } from 'zustand/react/shallow'
import { z } from 'zod'

import { AgentAvatar } from '@/components/agent-avatar'
import { ComposerBannerItem } from '@/components/chat/composer/ComposerBanner'
import { buildDiffStyles } from '@/components/diff-viewer-styles'
import { countDiffLines } from '@/components/pending-writes-panel'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import {
  approvePendingBashCommand,
  approvePendingWrite,
  fetchPendingBashCommands,
  fetchPendingWrites,
  rejectPendingBashCommand,
  rejectPendingWrite,
  resolveToolApproval,
  reviseDispatchPlan,
} from '@/lib/api'
import { cn } from '@/lib/utils'
import type { PendingBashCommand, PendingToolApproval, PendingWrite } from '@/shared/types'
import { useAppStore, usePendingBashCommands, usePendingWrites } from '@/stores/app-store'

const Diff = dynamic(() => import('react-diff-viewer-continued'), { ssr: false })
const toolArgsSchema = z.record(z.string(), z.unknown())
const DIFF_TAB_PREFIX = 'diff:'

export type UnifiedApprovalItem =
  | { kind: 'tool'; id: string; data: PendingToolApproval }
  | { kind: 'write'; id: string; data: PendingWrite }
  | { kind: 'bash'; id: string; data: PendingBashCommand }

/** 拉取并合并三类待审批项，供 BannerStack 判断可见性与渲染使用 */
export function useUnifiedApprovals(conversationId: string): UnifiedApprovalItem[] {
  const toolApprovals = useAppStore(useShallow((s) => s.runtimeApprovalsByConv[conversationId] ?? []))
  const pendingWrites = usePendingWrites(conversationId)
  const pendingBash = usePendingBashCommands(conversationId)
  const setPendingWrites = useAppStore((s) => s.setPendingWritesForConversation)
  const setPendingBash = useAppStore((s) => s.setPendingBashCommandsForConversation)

  useEffect(() => {
    let cancelled = false
    fetchPendingWrites(conversationId)
      .then((list) => {
        if (!cancelled) setPendingWrites(conversationId, list.filter((write) => !write.unified))
      })
      .catch((err) => console.warn('[ComposerApprovalBanner] fetch pending writes failed', err))
    fetchPendingBashCommands(conversationId)
      .then((list) => {
        if (!cancelled) setPendingBash(conversationId, list.filter((command) => !command.unified))
      })
      .catch((err) => console.warn('[ComposerApprovalBanner] fetch pending bash failed', err))
    return () => { cancelled = true }
  }, [conversationId, setPendingBash, setPendingWrites])

  return useMemo<UnifiedApprovalItem[]>(() => [
    ...toolApprovals.map((data): UnifiedApprovalItem => ({ kind: 'tool', id: `tool:${data.id}`, data })),
    ...pendingWrites.map((data): UnifiedApprovalItem => ({ kind: 'write', id: `write:${data.id}`, data })),
    ...pendingBash.map((data): UnifiedApprovalItem => ({ kind: 'bash', id: `bash:${data.id}`, data })),
  ], [toolApprovals, pendingWrites, pendingBash])
}

/** 统一聚焦式待审批条：一次仅聚焦 1 条（支持 1/N 翻页或展开全部），彻底消除多卡叠压 */
export function ComposerApprovalBanner({
  conversationId,
  items,
}: {
  conversationId: string
  items: UnifiedApprovalItem[]
}) {
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [showAll, setShowAll] = useState(false)

  if (items.length === 0) return null

  const foundIndex = selectedId ? items.findIndex((item) => item.id === selectedId) : -1
  const safeIndex = foundIndex >= 0 ? foundIndex : 0
  const visible = showAll ? items : [items[safeIndex]]

  return (
    <ComposerBannerItem tone="warning" className="space-y-1.5">
      {items.length > 1 && (
        <div className="flex items-center justify-between gap-2 text-[11px] text-amber-800 dark:text-amber-300">
          <span className="font-medium">待审批队列</span>
          <div className="flex items-center gap-1">
            {!showAll && (
              <>
                <Button
                  type="button"
                  size="icon-xs"
                  variant="ghost"
                  aria-label="上一条待审批"
                  disabled={safeIndex === 0}
                  onClick={() => setSelectedId(items[Math.max(0, safeIndex - 1)].id)}
                >
                  <ChevronLeft className="size-3.5" />
                </Button>
                <span className="min-w-9 text-center font-mono tabular-nums">
                  {safeIndex + 1} / {items.length}
                </span>
                <Button
                  type="button"
                  size="icon-xs"
                  variant="ghost"
                  aria-label="下一条待审批"
                  disabled={safeIndex >= items.length - 1}
                  onClick={() => setSelectedId(items[Math.min(items.length - 1, safeIndex + 1)].id)}
                >
                  <ChevronRight className="size-3.5" />
                </Button>
              </>
            )}
            <Button
              type="button"
              size="xs"
              variant="ghost"
              onClick={() => setShowAll((v) => !v)}
            >
              {showAll ? '单条聚焦' : `展开全部 (${items.length})`}
            </Button>
          </div>
        </div>
      )}
      <div className="space-y-1.5">
        {visible.map((item) => {
          if (item.kind === 'tool') return <ToolApprovalRow key={item.id} approval={item.data} />
          if (item.kind === 'write') return <PendingWriteRow key={item.id} conversationId={conversationId} pending={item.data} />
          return <PendingBashRow key={item.id} conversationId={conversationId} pending={item.data} />
        })}
      </div>
    </ComposerBannerItem>
  )
}

function ToolApprovalRow({ approval }: { approval: PendingToolApproval }) {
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
        action,
        editedArgs,
        rememberScope: action === 'approve' && remember ? 'exact' : undefined,
        reason: action === 'reject' ? reason.trim() || undefined : undefined,
      })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="space-y-1">
      <div className="flex flex-wrap items-center gap-2">
        <ShieldAlert className="size-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
        <span className="min-w-0 flex-1 truncate font-medium">
          待审批 · {approval.toolName} · <span className="font-normal text-muted-foreground">{approval.label}</span>
        </span>
        {(approval.mandatory || approval.risk) && (
          <span className="shrink-0 text-[11px] text-amber-800 dark:text-amber-300">
            {approval.mandatory ? '要求人工批准的命令' : approval.reviewDenied ? '评审建议拒绝' : `风险 ${approval.risk}`}
          </span>
        )}
        <div className="flex shrink-0 items-center gap-1">
          <Button size="xs" variant="outline" onClick={() => setOpen(true)}>
            {approval.allowEdits === false ? '详情' : '详情与编辑'}
          </Button>
          <Button size="xs" variant="ghost" disabled={busy} onClick={() => void resolve('reject', false)}>拒绝</Button>
          <Button size="xs" disabled={busy} onClick={() => void resolve('approve', false)}>批准</Button>
        </div>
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
              <Diff
                oldValue={approval.preview.oldContent ?? ''}
                newValue={content.slice(0, 50_000)}
                splitView
                leftTitle="当前内容"
                rightTitle="拟写入内容"
                useDarkTheme={dark}
                styles={buildDiffStyles(dark)}
              />
            </div>
          )}
          <label className="grid gap-1 text-sm">
            工具参数（JSON）
            <Textarea
              className="max-h-64 min-h-28 font-mono text-xs"
              value={args}
              readOnly={approval.allowEdits === false}
              onChange={(event) => setArgs(event.target.value)}
            />
          </label>
          {!approval.mandatory && (
            <label className="flex items-center gap-2 text-sm">
              <Checkbox checked={remember} onCheckedChange={setRemember} />
              记住本会话的这项操作
            </label>
          )}
          <Input
            aria-label="拒绝或修改原因"
            placeholder="拒绝或修改原因（可选）"
            value={reason}
            maxLength={2000}
            onChange={(event) => setReason(event.target.value)}
          />
          <div className="flex flex-wrap justify-end gap-2">
            {approval.toolName === 'delegate_task' && (
              <Button variant="outline" disabled={busy || !reason.trim()} onClick={() => void resolve('revise', false)}>
                要求修改
              </Button>
            )}
            <Button variant="ghost" disabled={busy} onClick={() => void resolve('reject', false)}>拒绝</Button>
            <Button disabled={busy} onClick={() => void resolve('approve', true)}>
              {args === initialArgs ? '批准' : '保存参数并批准'}
            </Button>
          </div>
          {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
        </DialogContent>
      </Dialog>
    </section>
  )
}

function PendingWriteRow({ conversationId, pending }: { conversationId: string; pending: PendingWrite }) {
  const agent = useAppStore((s) => s.agents[pending.agentId])
  const openFile = useAppStore((s) => s.openFile)
  const setActiveTab = useAppStore((s) => s.setActiveTab)
  const activeTab = useAppStore((s) => s.activeTabByConv[conversationId] ?? 'chat')
  const [busy, setBusy] = useState<null | 'approve' | 'reject'>(null)
  const [error, setError] = useState<string | null>(null)

  const isNew = pending.oldContent === null
  const tabId = `${DIFF_TAB_PREFIX}${pending.id}`
  const isViewing = activeTab === tabId
  const { added, removed } = useMemo(
    () => countDiffLines(pending.oldContent, pending.newContent),
    [pending.oldContent, pending.newContent],
  )

  const openDiff = () => {
    openFile(conversationId, tabId)
    setActiveTab(conversationId, tabId)
  }

  const handleAction = useCallback(async (action: 'approve' | 'reject') => {
    setBusy(action)
    setError(null)
    try {
      if (action === 'approve') await approvePendingWrite(conversationId, pending.id)
      else await rejectPendingWrite(conversationId, pending.id)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(null)
    }
  }, [conversationId, pending.id])

  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex shrink-0 items-center gap-1.5">
          {agent && <AgentAvatar agent={agent} size="xs" />}
          {isNew ? <FilePlus2 className="size-3.5 text-emerald-600" /> : <FilePenLine className="size-3.5 text-primary" />}
        </div>
        <div className="flex min-w-0 flex-1 items-baseline gap-1.5">
          <span className="shrink-0 font-medium">{isNew ? '创建' : '写入'}</span>
          <code className="min-w-0 truncate font-mono text-[11px]">{pending.path}</code>
          <span className="shrink-0 font-mono text-[10px]">
            {added > 0 && <span className="text-emerald-600">+{added}</span>}
            {added > 0 && removed > 0 && ' '}
            {removed > 0 && <span className="text-rose-600">−{removed}</span>}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <Button size="xs" variant={isViewing ? 'default' : 'outline'} onClick={openDiff}>
            {isViewing ? '查看中' : '查看更改'}
          </Button>
          <Button
            size="xs"
            variant="ghost"
            disabled={!!busy}
            onClick={() => void handleAction('reject')}
            className="text-rose-600 hover:bg-rose-50 hover:text-rose-700 dark:hover:bg-rose-950/30"
          >
            {busy === 'reject' ? <Loader2 className="size-3 animate-spin" /> : <X className="size-3" />}
            拒绝
          </Button>
          <Button size="xs" disabled={!!busy} onClick={() => void handleAction('approve')}>
            {busy === 'approve' ? <Loader2 className="size-3 animate-spin" /> : <Check className="size-3" />}
            应用
          </Button>
        </div>
      </div>
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
    </div>
  )
}

function PendingBashRow({ conversationId, pending }: { conversationId: string; pending: PendingBashCommand }) {
  const agent = useAppStore((s) => s.agents[pending.agentId])
  const [busy, setBusy] = useState<null | 'approve' | 'reject'>(null)
  const [error, setError] = useState<string | null>(null)

  const handleAction = useCallback(async (action: 'approve' | 'reject') => {
    setBusy(action)
    setError(null)
    try {
      if (action === 'approve') await approvePendingBashCommand(conversationId, pending.id)
      else await rejectPendingBashCommand(conversationId, pending.id)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(null)
    }
  }, [conversationId, pending.id])

  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex shrink-0 items-center gap-1.5">
          {agent && <AgentAvatar agent={agent} size="xs" />}
          <Terminal className="size-3.5 text-amber-600 dark:text-amber-400" />
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex items-baseline gap-1.5">
            <span className="shrink-0 font-medium">执行</span>
            <code className="min-w-0 truncate font-mono text-[11px]">{pending.command}</code>
          </div>
          {(pending.reason || pending.cwd) && (
            <div className="truncate text-[10px] text-muted-foreground">
              {pending.reason}{pending.reason && pending.cwd ? ' · ' : ''}<span className="font-mono">{pending.cwd}</span>
            </div>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <Button
            size="xs"
            variant="ghost"
            disabled={!!busy}
            onClick={() => void handleAction('reject')}
            className={cn('text-rose-600 hover:bg-rose-50 hover:text-rose-700 dark:hover:bg-rose-950/30')}
          >
            {busy === 'reject' ? <Loader2 className="size-3 animate-spin" /> : <X className="size-3" />}
            拒绝
          </Button>
          <Button size="xs" disabled={!!busy} onClick={() => void handleAction('approve')}>
            {busy === 'approve' ? <Loader2 className="size-3 animate-spin" /> : <Check className="size-3" />}
            执行
          </Button>
        </div>
      </div>
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
    </div>
  )
}
