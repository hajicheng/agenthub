'use client'

import { AlertTriangle } from 'lucide-react'
import { useEffect, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'
import type { BotGroup, BotRecord, ConversationWithMeta } from '@/db/schema'
import {
  createBotGroup,
  fetchBots,
  fetchConversations,
  updateBotGroupSettings,
  updateBotMemoryGrant,
} from '@/lib/api'
import { useAppStore } from '@/stores/app-store'

import { BotAvatar } from './bot-avatar'

export function GroupAvatar({ group }: { group: BotGroup }) {
  return <span className="relative inline-block size-9 shrink-0">
    {group.members.slice(0, 2).map((m, i) => <BotAvatar key={m.id} avatar={m.avatar}
      className={`absolute size-6 rounded-lg ring-2 ring-background ${i ? 'bottom-0 left-0' : 'right-0 top-0'}`} />)}
  </span>
}

export function BotGroupDialog({ bots, close }: { bots: BotRecord[]; close: () => void }) {
  const [title, setTitle] = useState('')
  const [ids, setIds] = useState<string[]>([])
  const [responder, setResponder] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const members = ids.map((id) => bots.find((b) => b.id === id)).filter((b): b is BotRecord => !!b)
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
  return <Dialog open onOpenChange={(open) => { if (!open && !busy) close() }}>
    <DialogContent className="max-h-[90dvh] gap-4 overflow-y-auto sm:max-w-md">
      <DialogTitle>新建 Bot 群聊</DialogTitle>
      <DialogDescription>选择至少两个 Bot。群聊使用独立工作区，默认不带入任何私聊记录与长期记忆。</DialogDescription>
      <input aria-label="群聊名称" placeholder="群聊名称" value={title} maxLength={100}
        className="rounded-lg border px-3 py-2" onChange={(e) => setTitle(e.target.value)} />
      <div>
        <p className="mb-1 text-xs text-muted-foreground">群成员 · 已选 {members.length} 位</p>
        <div className="max-h-64 overflow-auto">
          {bots.map((bot) => <label key={bot.id} className="flex cursor-pointer items-center gap-3 rounded-lg p-2 hover:bg-muted">
            <BotAvatar avatar={bot.avatar} className="size-9 rounded-xl" />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-medium">{bot.name}</span>
              <span className="block truncate text-xs text-muted-foreground">{bot.purpose || (bot.workflowId ? '编排 Bot' : '单个 Bot')}</span>
            </span>
            <input type="checkbox" aria-label={bot.name} checked={ids.includes(bot.id)} onChange={(e) => {
              setIds(e.target.checked ? [...ids, bot.id] : ids.filter((id) => id !== bot.id))
              if (responder === bot.id) setResponder('')
            }} />
          </label>)}
          {bots.length < 2 && <p className="py-3 text-sm text-muted-foreground">请先在 Bots 中创建至少两个 Bot。</p>}
        </div>
      </div>
      <label className="grid gap-1.5 text-sm">默认回复
        <select className="rounded-lg border bg-background px-3 py-2" value={responder} onChange={(e) => setResponder(e.target.value)}>
          <option value="">全员回复</option>
          {members.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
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

export function BotGroupSettingsDialog({
  conversation,
  onOpenChange,
}: {
  conversation: ConversationWithMeta
  onOpenChange: (open: boolean) => void
}) {
  const group = conversation.botGroup
  const [defaultBotId, setDefaultBotId] = useState(group?.defaultBotId ?? '')
  const [grantedMap, setGrantedMap] = useState<Record<string, boolean>>(() =>
    Object.fromEntries((group?.members ?? []).map((m) => [m.id, Boolean(m.memoryGranted)])),
  )
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  useEffect(() => {
    setDefaultBotId(group?.defaultBotId ?? '')
    setGrantedMap(Object.fromEntries((group?.members ?? []).map((m) => [m.id, Boolean(m.memoryGranted)])))
  }, [group])

  if (!group) return null

  async function saveDefaultResponder(nextId: string) {
    setDefaultBotId(nextId)
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const updated = await updateBotGroupSettings(conversation.id, { defaultBotId: nextId || null })
      useAppStore.getState().upsertConversation(updated)
      setNotice('默认回复者已更新')
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }

  async function toggleMemberGrant(botId: string, allowed: boolean) {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await updateBotMemoryGrant(botId, {
        scopeKind: 'group_chat',
        scopeId: conversation.id,
        nodeId: '',
        allowed,
      })
      setGrantedMap((prev) => ({ ...prev, [botId]: allowed }))
      const [allConvs, allBots] = await Promise.all([fetchConversations(), fetchBots()])
      useAppStore.getState().setConversations(allConvs)
      useAppStore.getState().setBots(allBots)
      setNotice(allowed ? '已开启该成员在本群的长期记忆读取' : '已关闭该成员在本群的长期记忆读取')
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!busy) onOpenChange(open) }}>
      <DialogContent className="max-h-[90dvh] gap-4 overflow-y-auto sm:max-w-md">
        <DialogTitle>群聊设置 · {conversation.title}</DialogTitle>
        <DialogDescription>
          管理默认回复者与每位成员在本群直接发言时的长期记忆读取权限。
        </DialogDescription>

        <label className="grid gap-1.5 text-xs">
          <span className="font-medium text-muted-foreground">默认回复成员</span>
          <select
            aria-label="默认回复成员"
            value={defaultBotId}
            disabled={busy}
            onChange={(e) => void saveDefaultResponder(e.target.value)}
            className="rounded-lg border bg-background px-3 py-2 text-sm"
          >
            <option value="">全员回复</option>
            {group.members.map((m) => (
              <option key={m.id} value={m.id}>{m.name}{m.missing ? '（已缺失）' : ''}</option>
            ))}
          </select>
        </label>

        <div className="space-y-2">
          <div className="text-xs font-medium text-muted-foreground">成员长期记忆读取授权（默认关闭）</div>
          <div className="flex items-start gap-2 rounded-xl border border-amber-500/35 bg-amber-500/10 p-2.5 text-[11px] text-amber-800 dark:text-amber-300">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
            <span>
              开启后，该成员可用的整份长期记忆可能被模型在回复中复述，进而被本群其他成员或用户看到。此授权仅作用于当前群聊直接发言，不会自动带入任何编排节点。
            </span>
          </div>
          <div className="space-y-1.5">
            {group.members.map((member) => (
              <label key={member.id} className="flex items-center justify-between gap-2 rounded-lg border px-3 py-2 text-xs">
                <span className="flex min-w-0 items-center gap-2">
                  <BotAvatar avatar={member.avatar} className="size-7 rounded-lg" />
                  <span className="min-w-0">
                    <span className="block truncate font-medium text-foreground">
                      {member.name}
                      {member.missing && <span className="ml-1 text-destructive">（已缺失）</span>}
                      {member.state === 'archived' && <span className="ml-1 text-amber-600">（已归档）</span>}
                    </span>
                    <span className="block truncate text-[11px] text-muted-foreground">
                      {grantedMap[member.id] ? '本群可直接读取其长期记忆' : '未授权读取长期记忆'}
                    </span>
                  </span>
                </span>
                <input
                  type="checkbox"
                  aria-label={`允许 ${member.name} 在本群读取长期记忆`}
                  checked={Boolean(grantedMap[member.id])}
                  disabled={busy || member.missing}
                  onChange={(e) => void toggleMemberGrant(member.id, e.target.checked)}
                  className="size-4 accent-primary"
                />
              </label>
            ))}
          </div>
        </div>

        {notice && <p role="status" className="text-xs text-emerald-600 dark:text-emerald-400">{notice}</p>}
        {error && <p role="alert" className="text-xs text-destructive">{error}</p>}

        <div className="flex justify-end">
          <Button type="button" variant="outline" disabled={busy} onClick={() => onOpenChange(false)}>关闭</Button>
        </div>
      </DialogContent>
    </Dialog>
  )
}
