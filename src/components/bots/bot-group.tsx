'use client'

import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'
import type { BotGroup, ConversationRow } from '@/db/schema'
import { createBotGroup } from '@/lib/api'
import { useAppStore } from '@/stores/app-store'
import { BotAvatar } from './bot-avatar'

export function GroupAvatar({ group }: { group: BotGroup }) {
  return <span className="relative inline-block size-9 shrink-0">
    {group.members.slice(0, 2).map((m, i) => <BotAvatar key={m.id} avatar={m.avatar}
      className={`absolute size-6 rounded-lg ring-2 ring-background ${i ? 'bottom-0 left-0' : 'right-0 top-0'}`} />)}
  </span>
}

export function BotGroupDialog({ bots, close }: { bots: ConversationRow[]; close: () => void }) {
  const [title, setTitle] = useState('')
  const [ids, setIds] = useState<string[]>([])
  const [responder, setResponder] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const members = ids.map(id => bots.find(b => b.id === id)).filter(b => !!b)
  const ready = title.trim() && members.length >= 2 && !busy
  async function submit() {
    if (!ready) return
    setBusy(true)
    try {
      const group = await createBotGroup({ title: title.trim(), botIds: ids, defaultBotId: responder || null })
      const store = useAppStore.getState()
      store.upsertConversation(group)
      store.setActiveConversation(group.id)
      close()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
      setBusy(false)
    }
  }
  return <Dialog open onOpenChange={open => { if (!open && !busy) close() }}>
    <DialogContent className="max-h-[90dvh] gap-4 overflow-y-auto sm:max-w-md">
      <DialogTitle>新建 Bot 群聊</DialogTitle>
      <DialogDescription>选择至少两个 Bot。群聊使用独立工作区，不带入私聊记录。</DialogDescription>
      <input aria-label="群聊名称" placeholder="群聊名称" value={title} maxLength={100}
        className="rounded-lg border px-3 py-2" onChange={e => setTitle(e.target.value)} />
      <div>
        <p className="mb-1 text-xs text-muted-foreground">群成员 · 已选 {members.length} 位</p>
        <div className="max-h-64 overflow-auto">
          {bots.map(bot => <label key={bot.id} className="flex cursor-pointer items-center gap-3 rounded-lg p-2 hover:bg-muted">
            <BotAvatar avatar={bot.botProfile?.avatar} className="size-9 rounded-xl" />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-medium">{bot.title}</span>
              <span className="block truncate text-xs text-muted-foreground">{bot.botProfile?.purpose || (bot.workflowId ? '编排 Bot' : '单个 Bot')}</span>
            </span>
            <input type="checkbox" aria-label={bot.title} checked={ids.includes(bot.id)} onChange={e => {
              setIds(e.target.checked ? [...ids, bot.id] : ids.filter(id => id !== bot.id))
              if (responder === bot.id) setResponder('')
            }} />
          </label>)}
          {bots.length < 2 && <p className="py-3 text-sm text-muted-foreground">请先在 Bots 中创建至少两个 Bot。</p>}
        </div>
      </div>
      <label className="grid gap-1.5 text-sm">默认回复
        <select className="rounded-lg border bg-background px-3 py-2" value={responder} onChange={e => setResponder(e.target.value)}>
          <option value="">全员回复</option>
          {members.map(m => <option key={m.id} value={m.id}>{m.title}</option>)}
        </select>
        <span className="text-xs text-muted-foreground">发送时可用 @ 指定一位或多位成员。</span>
      </label>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <div className="flex justify-end gap-2">
        <Button variant="ghost" disabled={busy} onClick={close}>取消</Button>
        <Button disabled={!ready} onClick={() => void submit()}>创建群聊</Button>
      </div>
    </DialogContent>
  </Dialog>
}