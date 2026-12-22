'use client'

import { useState } from 'react'

import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { BotConflictError, fetchBotFile, fetchBots, updateBotFile } from '@/lib/api'
import { useAppStore } from '@/stores/app-store'

import { BotAvatar } from './bot-avatar'

export interface MemoryTargetOption {
  id: string
  name: string
  avatar?: string
}

export function SaveToMemoryDialog({
  initialText,
  targets,
  defaultBotId,
  requireExplicitChoice = false,
  onOpenChange,
}: {
  initialText: string
  targets: MemoryTargetOption[]
  defaultBotId?: string
  requireExplicitChoice?: boolean
  onOpenChange: (open: boolean) => void
}) {
  const [selectedBotId, setSelectedBotId] = useState(
    requireExplicitChoice ? '' : (defaultBotId ?? targets[0]?.id ?? ''),
  )
  const [text, setText] = useState(initialText.trim())
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const ready = Boolean(selectedBotId && text.trim() && !busy)

  async function confirmSave() {
    if (!ready) return
    setBusy(true)
    setError('')
    try {
      const current = await fetchBotFile(selectedBotId, 'memory')
      const cleanedLine = text.trim().replace(/\r?\n+/g, ' ')
      const formattedLine = cleanedLine.startsWith('- ') ? cleanedLine : `- ${cleanedLine}`
      const prefix = current.content.trimEnd()
      const nextContent = prefix ? `${prefix}\n${formattedLine}\n` : `${formattedLine}\n`
      await updateBotFile(selectedBotId, 'memory', {
        expectedRevision: current.revision,
        content: nextContent,
      })
      useAppStore.getState().setBots(await fetchBots())
      onOpenChange(false)
    } catch (cause) {
      if (cause instanceof BotConflictError) {
        setError(`保存时遇到版本冲突（当前版本 v${cause.currentRevision}），请重试`)
      } else {
        setError(cause instanceof Error ? cause.message : String(cause))
      }
      setBusy(false)
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!busy) onOpenChange(open) }}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>记到 Bot 长期记忆</DialogTitle>
          <DialogDescription>
            仅保存下方你确认过的纯文本，不包含思考过程、附件内容或工具输出。
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          <div className="space-y-1.5">
            <label htmlFor="save-memory-target" className="text-xs font-medium text-muted-foreground">
              目标 Bot
            </label>
            <select
              id="save-memory-target"
              aria-label="选择目标 Bot"
              value={selectedBotId}
              onChange={(e) => setSelectedBotId(e.target.value)}
              className="w-full rounded-lg border bg-background px-3 py-2 text-sm"
            >
              {requireExplicitChoice && <option value="">请明确选择一位群成员 Bot…</option>}
              {targets.map((bot) => (
                <option key={bot.id} value={bot.id}>
                  {bot.name}
                </option>
              ))}
            </select>
            {selectedBotId && (() => {
              const target = targets.find((t) => t.id === selectedBotId)
              return target ? (
                <div className="flex items-center gap-2 text-xs text-muted-foreground">
                  <BotAvatar avatar={target.avatar} className="size-5 rounded-md" />
                  <span>将写入「{target.name}」的 MEMORY.md</span>
                </div>
              ) : null
            })()}
          </div>

          <div className="space-y-1.5">
            <label htmlFor="save-memory-text" className="text-xs font-medium text-muted-foreground">
              待保存纯文本预览（可编辑）
            </label>
            <textarea
              id="save-memory-text"
              aria-label="待保存记忆内容"
              rows={4}
              value={text}
              onChange={(e) => setText(e.target.value)}
              className="w-full resize-y rounded-xl border bg-background px-3 py-2 text-sm leading-relaxed outline-none focus:border-ring"
            />
          </div>

          {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
        </div>

        <DialogFooter>
          <Button type="button" variant="ghost" disabled={busy} onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button type="button" disabled={!ready} onClick={() => void confirmSave()}>
            {busy ? '保存中…' : '确认保存到记忆'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
