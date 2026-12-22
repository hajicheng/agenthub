'use client'

import { BotMessageSquare, Plus, Search } from 'lucide-react'
import { useState } from 'react'

import { BotAvatar } from '@/components/bots/bot-avatar'
import { GroupAvatar } from '@/components/bots/bot-group'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { useBotList, useConversationList } from '@/stores/app-store'

export interface BotPickSelection {
  botId: string
  targetKind: 'bot' | 'group'
  title: string
}

export function WorkflowBotPicker({ disabled, onPick }: {
  disabled: boolean
  onPick: (choice: BotPickSelection) => void
}) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('全部')
  const standaloneBots = useBotList().filter((b) => b.state === 'active')
  const groups = useConversationList().filter((c) => c.isBot && !!c.botGroup && !c.archived)
  const needle = query.trim().toLowerCase()

  const filteredBots = standaloneBots.filter((b) =>
    [b.name, b.purpose].some((text) => text?.toLowerCase().includes(needle)),
  )
  const filteredGroups = groups.filter((c) =>
    [c.title, ...(c.botGroup?.members.map((m) => m.name) ?? [])].some((text) => text?.toLowerCase().includes(needle)),
  )

  const hasAnySource = standaloneBots.length > 0 || groups.length > 0
  const hasVisibleMatch =
    (category !== '单个 Bot' && filteredGroups.length > 0) ||
    (category !== '群聊' && filteredBots.length > 0)

  return <Popover open={open} onOpenChange={(value) => { setOpen(value); setQuery(''); setCategory('全部') }}>
    <PopoverTrigger disabled={disabled} aria-label="选择 Bots"
      className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-lg bg-sky-400/15 px-2.5 text-xs font-medium text-sky-200 hover:bg-sky-400/25 disabled:opacity-40">
      <BotMessageSquare className="size-4" />选择 Bots
    </PopoverTrigger>
    <PopoverContent align="end" className="dark max-h-[var(--available-height)] w-80 gap-1.5 rounded-xl border border-white/10 bg-[#17171b] p-2 text-white shadow-xl">
      <div className="px-2 py-1">
        <h3 className="font-medium">添加到当前编排</h3>
        <p className="mt-1 text-xs text-muted-foreground">点选添加一个节点。不复制私聊历史、长期记忆授权或项目目录。</p>
      </div>
      <label className="flex items-center gap-2 rounded-lg bg-muted px-2.5 py-2">
        <Search className="size-4 text-muted-foreground" />
        <input placeholder="搜索 Bot、群聊或成员" value={query} onChange={(e) => setQuery(e.target.value)}
          className="min-w-0 flex-1 bg-transparent outline-none" />
      </label>
      <div className="flex gap-1 rounded-lg bg-black/30 p-1">
        {['全部', '单个 Bot', '群聊'].map((tab) => <button key={tab} type="button" aria-pressed={category === tab}
          className="flex-1 rounded-md py-1 text-xs text-white/60 hover:text-white aria-pressed:bg-white/15 aria-pressed:text-white"
          onClick={() => setCategory(tab)}>{tab}</button>)}
      </div>
      <div key={category} className="min-h-0 max-h-[min(50vh,24rem)] overflow-auto">
        {category !== '单个 Bot' && filteredGroups.length > 0 && (
          <section aria-label="群聊">
            <h4 className="px-2 pt-3 pb-1 text-xs font-medium text-muted-foreground">群聊 · {filteredGroups.length}</h4>
            {filteredGroups.map((c) => (
              <button
                key={c.id}
                type="button"
                aria-label={`添加群聊节点 ${c.title}`}
                onClick={() => {
                  onPick({ botId: c.id, targetKind: 'group', title: c.title })
                  setOpen(false)
                  setQuery('')
                }}
                className="flex w-full items-center gap-2.5 rounded-lg px-2 py-2 text-left hover:bg-muted"
              >
                {c.botGroup && <GroupAvatar group={c.botGroup} />}
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-medium">{c.title}</span>
                  <span className="block truncate text-xs text-muted-foreground">
                    {c.botGroup?.members.map((m) => m.name).join('、')}
                  </span>
                </span>
                <Plus className="size-4 text-sky-300" />
              </button>
            ))}
          </section>
        )}
        {category !== '群聊' && filteredBots.length > 0 && (
          <section aria-label="单个 Bot">
            <h4 className="px-2 pt-3 pb-1 text-xs font-medium text-muted-foreground">单个 Bot · {filteredBots.length}</h4>
            {filteredBots.map((b) => (
              <button
                key={b.id}
                type="button"
                aria-label={`添加单个 Bot节点 ${b.name}`}
                onClick={() => {
                  onPick({ botId: b.id, targetKind: 'bot', title: b.name })
                  setOpen(false)
                  setQuery('')
                }}
                className="flex w-full items-center gap-2.5 rounded-lg px-2 py-2 text-left hover:bg-muted"
              >
                <BotAvatar avatar={b.avatar} className="size-9 rounded-xl" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-medium">{b.name}</span>
                  <span className="block truncate text-xs text-muted-foreground">
                    {b.purpose || (b.sourceKind === 'workflow' ? '编排 Bot' : '单个 Bot')}
                  </span>
                </span>
                <Plus className="size-4 text-sky-300" />
              </button>
            ))}
          </section>
        )}
        {!hasVisibleMatch && <p className="p-4 text-center text-xs text-muted-foreground">
          {hasAnySource ? '没有匹配的 Bot 或群聊' : '请先在左侧 Bots 中创建 Bot 或群聊'}
        </p>}
      </div>
    </PopoverContent>
  </Popover>
}
