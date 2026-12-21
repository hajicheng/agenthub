'use client'

import { Check, ChevronDown, Folder, FolderOpen, FolderPlus } from 'lucide-react'
import { useState } from 'react'

import { DirPickerDialog } from '@/components/dir-picker-dialog'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import type { ConversationWithMeta } from '@/db/schema'
import { switchConversationWorkspace } from '@/lib/api'
import { useAppStore } from '@/stores/app-store'

const RECENT_KEY = 'agenthub:recent-workspaces'

export function recentPaths() {
  let saved: string[] = []
  try {
    const paths: unknown = JSON.parse(localStorage.getItem(RECENT_KEY) ?? '[]')
    if (Array.isArray(paths)) saved = paths.filter((item): item is string => typeof item === 'string' && !!item)
  } catch { /* Storage may be disabled. */ }
  const bound = Object.values(useAppStore.getState().conversations)
    .sort((a, b) => b.updatedAt - a.updatedAt)
    .flatMap((conv) => conv.workspaceBoundPath ? [conv.workspaceBoundPath] : [])
  return [...new Set([...saved, ...bound])].slice(0, 6)
}

function label(path: string | null) {
  return path ? path.split(/[\\/]/).filter(Boolean).at(-1) || path : '无项目'
}

export function ComposerWorkspaceControl({ conversation, disabled, onBusy, onError }: {
  conversation: ConversationWithMeta
  disabled: boolean
  onBusy: (busy: boolean) => void
  onError: (error: string | null) => void
}) {
  const { id, workspaceBoundPath: current } = conversation
  const [recent, setRecent] = useState<string[]>([])
  const [browsing, setBrowsing] = useState(false)
  const [target, setTarget] = useState<string | null | undefined>(undefined)
  const busy = useAppStore((s) =>
    s.backgroundTasksByConv[id]?.some((task) => ['running', 'input_required'].includes(task.status)) ||
    Object.values(s.runsByConv[id] ?? {}).some((run) => run.state === 'paused' || run.status === 'running') ||
    Object.values(s.workflowRuns).some((run) => run.conversationId === id && run.status === 'paused'))
  const locked = disabled || busy

  async function apply(path: string | null, confirmed: boolean) {
    if (locked || path === current) return
    setTarget(undefined)
    onBusy(true)
    onError(null)
    try {
      const next = await switchConversationWorkspace(id, path, confirmed)
      useAppStore.getState().upsertConversation(next)
      const paths = [next.workspaceBoundPath, current, ...recentPaths()].filter(Boolean)
      try { localStorage.setItem(RECENT_KEY, JSON.stringify([...new Set(paths)].slice(0, 6))) } catch { /* Optional cache. */ }
    } catch (error) {
      onError(error instanceof Error ? error.message : '切换工作目录失败')
    } finally {
      onBusy(false)
    }
  }

  function choose(path: string | null) {
    if (locked || path === current) return
    if (useAppStore.getState().messageIdsByConv[id]?.length !== 0) setTarget(path)
    else void apply(path, false)
  }

  return <>
    <DropdownMenu modal={false} onOpenChange={(open) => { if (open) setRecent(recentPaths()) }}>
      <DropdownMenuTrigger
        disabled={locked}
        aria-label={`工作目录：${current ?? '无项目'}`}
        title={locked ? '任务结束后可切换工作目录' : current ?? '无项目 · 使用独立沙箱'}
        render={<Button type="button" variant="ghost" size="xs"
          className="h-7 rounded-full px-2 text-xs text-muted-foreground hover:text-foreground" />}
      >
        <Folder className="size-3.5" />
        <span className="max-w-28 truncate">{label(current)}</span>
        <ChevronDown className="size-3 opacity-60" />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" side="top" className="w-72 max-w-[90vw]">
        <DropdownMenuItem onClick={() => choose(null)}>
          <Folder />无项目（沙箱）{!current && <Check className="ml-auto" />}
        </DropdownMenuItem>
        {recent.length > 0 && <>
          <DropdownMenuSeparator />
          <div className="px-2 py-1 text-xs text-muted-foreground">最近使用</div>
          {recent.map((path) => (
            <DropdownMenuItem key={path} title={path} onClick={() => choose(path)}>
              <FolderOpen />
              <span className="min-w-0 flex-1">
                <span className="block truncate">{label(path)}</span>
                <span className="block truncate text-xs text-muted-foreground" dir="rtl"><bdi>{path}</bdi></span>
              </span>
              {path === current && <Check />}
            </DropdownMenuItem>
          ))}
        </>}
        <DropdownMenuSeparator />
        <DropdownMenuItem onClick={() => setBrowsing(true)}><FolderPlus />打开本地目录…</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
    {browsing && <DirPickerDialog open onOpenChange={setBrowsing} onSelect={choose} />}
    <Dialog open={target !== undefined} onOpenChange={(open) => { if (!open) setTarget(undefined) }}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>切换工作目录？</DialogTitle>
          <DialogDescription className="break-all">
            {target ? `Agent 将可读写本地目录 ${target}。` : '将返回此会话的独立沙箱。'}
            聊天记录会保留，文件不会随之移动。切换后将关闭文件标签，重建 Agent 会话并清除之前的工具授权。
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" onClick={() => setTarget(undefined)}>取消</Button>
          <Button disabled={locked || target === undefined} onClick={() => target !== undefined && void apply(target, true)}>确认切换</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </>
}
