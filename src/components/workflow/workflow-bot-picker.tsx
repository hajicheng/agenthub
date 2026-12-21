'use client'

import { BotMessageSquare, Plus, Search } from 'lucide-react'
import { useState } from 'react'
import { BotAvatar } from '@/components/bots/bot-avatar'
import { GroupAvatar } from '@/components/bots/bot-group'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import type { ConversationRow } from '@/db/schema'
import { useConversationList } from '@/stores/app-store'

export function WorkflowBotPicker({ disabled, onPick }: {
  disabled: boolean
  onPick: (bot: ConversationRow) => void
}) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('全部')
  const bots = useConversationList().filter(c => c.isBot && !c.archived)
  const filtered = bots.filter(c => [c.title, c.botProfile?.purpose, ...(c.botGroup?.members.map(m => m.name) ?? [])]
    .some(text => text?.toLowerCase().includes(query.trim().toLowerCase())))

  return <Popover open={open} onOpenChange={value => { setOpen(value); setQuery(''); setCategory('全部') }}>
    <PopoverTrigger disabled={disabled} aria-label="选择 Bots"
      className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-lg bg-sky-400/15 px-2.5 text-xs font-medium text-sky-200 hover:bg-sky-400/25 disabled:opacity-40">
      <BotMessageSquare className="size-4" />选择 Bots
    </PopoverTrigger>
    <PopoverContent align="end" className="dark max-h-[var(--available-height)] w-80 gap-1.5 rounded-xl border border-white/10 bg-[#17171b] p-2 text-white shadow-xl">
      <div className="px-2 py-1">
        <h3 className="font-medium">添加到当前编排</h3>
        <p className="mt-1 text-xs text-muted-foreground">点选添加一个节点。群聊成员依次执行，合并输出。</p>
      </div>
      <label className="flex items-center gap-2 rounded-lg bg-muted px-2.5 py-2">
        <Search className="size-4 text-muted-foreground" />
        <input placeholder="搜索 Bot、群聊或成员" value={query} onChange={e => setQuery(e.target.value)}
          className="min-w-0 flex-1 bg-transparent outline-none" />
      </label>
      <div className="flex gap-1 rounded-lg bg-black/30 p-1">
        {['全部', '单个 Bot', '群聊'].map(tab => <button key={tab} type="button" aria-pressed={category === tab}
          className="flex-1 rounded-md py-1 text-xs text-white/60 hover:text-white aria-pressed:bg-white/15 aria-pressed:text-white"
          onClick={() => setCategory(tab)}>{tab}</button>)}
      </div>
      <div key={category} className="min-h-0 max-h-[min(50vh,24rem)] overflow-auto">
        {['群聊', '单个 Bot'].map(label => {
          if (category !== '全部' && category !== label) return null
          const choices = filtered.filter(c => !!c.botGroup === (label === '群聊'))
          if (!choices.length) return null
          return <section key={label} aria-label={label}>
            <h4 className="px-2 pt-3 pb-1 text-xs font-medium text-muted-foreground">{label} · {choices.length}</h4>
            {choices.map(c => <button key={c.id} type="button" aria-label={`添加${label}节点 ${c.title}`}
              onClick={() => { onPick(c); setOpen(false); setQuery('') }}
              className="flex w-full items-center gap-2.5 rounded-lg px-2 py-2 text-left hover:bg-muted">
              {c.botGroup ? <GroupAvatar group={c.botGroup} /> : <BotAvatar avatar={c.botProfile?.avatar} className="size-9 rounded-xl" />}
              <span className="min-w-0 flex-1">
                <span className="block truncate font-medium">{c.title}</span>
                <span className="block truncate text-xs text-muted-foreground">
                  {c.botGroup ? c.botGroup.members.map(m => m.name).join('、') : c.botProfile?.purpose || (c.workflowId ? '编排 Bot' : '单个 Bot')}
                </span>
              </span>
              <Plus className="size-4 text-sky-300" />
            </button>)}
          </section>
        })}
        {!filtered.some(c => category === '全部' || !!c.botGroup === (category === '群聊')) && <p className="p-4 text-center text-xs text-muted-foreground">
          {bots.length ? '没有匹配的 Bot 或群聊' : '请先在左侧 Bots 中创建 Bot 或群聊'}
        </p>}
      </div>
    </PopoverContent>
  </Popover>
}