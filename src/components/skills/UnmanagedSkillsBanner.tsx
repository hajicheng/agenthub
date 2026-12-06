'use client'

import { AlertCircle, FolderInput, Link2 } from 'lucide-react'
import { useState } from 'react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { useSkillsStore } from '@/stores/skills-store'

export function UnmanagedSkillsBanner() {
  const unmanagedCount = useSkillsStore((s) => s.unmanagedCount)
  const unmanagedItems = useSkillsStore((s) => s.unmanagedItems)
  const loadUnmanaged = useSkillsStore((s) => s.loadUnmanaged)
  const importUnmanaged = useSkillsStore((s) => s.importUnmanaged)
  const ignoreUnmanaged = useSkillsStore((s) => s.ignoreUnmanaged)

  const [open, setOpen] = useState(false)
  const [selectedHashes, setSelectedHashes] = useState<string[]>([])
  const [mode, setMode] = useState<'move_and_link' | 'copy_only'>('move_and_link')
  const [onConflict, setOnConflict] = useState<'rename' | 'overwrite' | 'skip'>('rename')
  const [submitting, setSubmitting] = useState(false)

  if (unmanagedCount <= 0) return null

  const handleOpenModal = async () => {
    setOpen(true)
    await loadUnmanaged()
    const fresh = useSkillsStore.getState().unmanagedItems
    setSelectedHashes(fresh.map((i) => `${i.targetId}:${i.pathHash}`))
  }

  const toggleItem = (key: string) => {
    setSelectedHashes((prev) =>
      prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key],
    )
  }

  const chosenItems = unmanagedItems.filter((item) =>
    selectedHashes.includes(`${item.targetId}:${item.pathHash}`),
  )

  const handleImport = async () => {
    if (chosenItems.length === 0) return
    setSubmitting(true)
    try {
      await importUnmanaged(
        chosenItems.map((i) => ({ targetId: i.targetId, rawPath: i.rawPath, slug: i.slug })),
        mode,
        onConflict,
      )
      setOpen(false)
    } finally {
      setSubmitting(false)
    }
  }

  const handleIgnoreAll = async () => {
    setSubmitting(true)
    try {
      await loadUnmanaged()
      const fresh = useSkillsStore.getState().unmanagedItems
      if (fresh.length > 0) {
        await ignoreUnmanaged(fresh.map((i) => ({ targetId: i.targetId, rawPath: i.rawPath })))
      }
    } finally {
      setSubmitting(false)
    }
  }

  const handleIgnoreSelected = async () => {
    if (chosenItems.length === 0) return
    setSubmitting(true)
    try {
      await ignoreUnmanaged(
        chosenItems.map((i) => ({ targetId: i.targetId, rawPath: i.rawPath })),
      )
      setSelectedHashes([])
      if (useSkillsStore.getState().unmanagedItems.length === 0) {
        setOpen(false)
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-2.5 text-sm">
        <div className="flex items-center gap-2 text-amber-800 dark:text-amber-300">
          <AlertCircle className="size-4 shrink-0" />
          <span>本机有 {unmanagedCount} 个 Skill 不在 AgentHub 管理中。</span>
        </div>
        <div className="flex items-center gap-2">
          <Button size="sm" variant="default" onClick={() => void handleOpenModal()}>
            <FolderInput className="mr-1.5 size-3.5" />
            查看并导入
          </Button>
          <Button
            size="sm"
            variant="ghost"
            disabled={submitting}
            onClick={() => void handleIgnoreAll()}
          >
            全部忽略
          </Button>
        </div>
      </div>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>导入未纳管的 Skill</DialogTitle>
            <DialogDescription>
              勾选要纳入 AgentHub SSOT 中心仓管理的 Skill。若原目录已是指向其他工具的软链接，建议选择「仅复制」以免影响原管理工具。
            </DialogDescription>
          </DialogHeader>

          <div className="max-h-72 space-y-2 overflow-y-auto pr-1">
            {unmanagedItems.map((item) => {
              const key = `${item.targetId}:${item.pathHash}`
              const checked = selectedHashes.includes(key)
              return (
                <label
                  key={key}
                  className="flex cursor-pointer items-start gap-2.5 rounded-lg border border-border p-2.5 hover:bg-muted/40"
                >
                  <Checkbox
                    checked={checked}
                    onCheckedChange={() => toggleItem(key)}
                    className="mt-0.5"
                  />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-sm font-medium">{item.name}</span>
                      <Badge variant="outline" className="text-[10px]">
                        {item.targetName}
                      </Badge>
                      <span className="text-[11px] text-muted-foreground">
                        {item.fileCount} 个文件
                      </span>
                      {item.isLink && (
                        <Badge variant="secondary" className="gap-1 text-[10px]">
                          <Link2 className="size-2.5" />
                          外部链接
                        </Badge>
                      )}
                      {item.conflict && (
                        <Badge variant="destructive" className="text-[10px]">
                          同名冲突
                        </Badge>
                      )}
                    </div>
                    {item.description && (
                      <p className="mt-0.5 line-clamp-1 text-xs text-muted-foreground">
                        {item.description}
                      </p>
                    )}
                    <p className="mt-0.5 truncate font-mono text-[11px] text-muted-foreground/80">
                      {item.rawPath}
                    </p>
                  </div>
                </label>
              )
            })}
          </div>

          <div className="grid grid-cols-2 gap-3 rounded-lg bg-muted/40 p-3 text-xs">
            <label className="space-y-1">
              <span className="font-medium text-muted-foreground">导入模式</span>
              <select
                value={mode}
                onChange={(e) => setMode(e.target.value as 'move_and_link' | 'copy_only')}
                className="w-full rounded-md border border-input bg-background px-2 py-1.5 text-xs"
              >
                <option value="move_and_link">移入 SSOT 并在原处建链接（推荐）</option>
                <option value="copy_only">仅复制到 SSOT（保留原目录）</option>
              </select>
            </label>
            <label className="space-y-1">
              <span className="font-medium text-muted-foreground">同名冲突处理</span>
              <select
                value={onConflict}
                onChange={(e) => setOnConflict(e.target.value as 'rename' | 'overwrite' | 'skip')}
                className="w-full rounded-md border border-input bg-background px-2 py-1.5 text-xs"
              >
                <option value="rename">自动重命名（追加 -2）</option>
                <option value="overwrite">覆盖已有 SSOT</option>
                <option value="skip">跳过冲突项</option>
              </select>
            </label>
          </div>

          <DialogFooter className="flex-wrap justify-between gap-2">
            <Button
              variant="ghost"
              size="sm"
              disabled={submitting || chosenItems.length === 0}
              onClick={() => void handleIgnoreSelected()}
            >
              忽略选中项
            </Button>
            <div className="flex items-center gap-2">
              <Button variant="outline" onClick={() => setOpen(false)}>
                取消
              </Button>
              <Button
                disabled={submitting || chosenItems.length === 0}
                onClick={() => void handleImport()}
              >
                {submitting ? '导入中...' : `导入选中 (${chosenItems.length})`}
              </Button>
            </div>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
