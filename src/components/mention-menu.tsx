'use client'

import { Fragment, useEffect, useRef } from 'react'

import { AgentAvatar } from '@/components/agent-avatar'
import { BotAvatar } from '@/components/bots/bot-avatar'
import type { AgentRow, BotGroup } from '@/db/schema'
import { cn } from '@/lib/utils'

export function MentionMenu({ options, highlightedIndex, onHighlight, onSelect, botGroup }: {
  botGroup?: BotGroup | null
  options: { agent: AgentRow; member: boolean }[]
  highlightedIndex: number
  onHighlight(index: number): void
  onSelect(agent: AgentRow): void
}) {
  const active = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    active.current?.scrollIntoView({ block: 'nearest' })
  }, [highlightedIndex, options])
  if (!options.length) return null
  return (
    <div role="listbox" aria-label={botGroup ? '选择群成员' : '选择 Agent'} className="absolute bottom-full left-3 right-3 z-20 mb-2 max-h-64 overflow-y-auto rounded-lg border bg-popover p-1 shadow-md">
      {options.map(({ agent, member }, index) => (
        <Fragment key={agent.id}>
          {options[index - 1]?.member !== member && (
            <div className="px-2 py-1 text-xs text-muted-foreground">{member ? '当前会话成员' : '其他可用 Agent'}</div>
          )}
          <button type="button" role="option" aria-selected={highlightedIndex === index}
            ref={highlightedIndex === index ? active : undefined}
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => onSelect(agent)}
            onMouseMove={() => onHighlight(index)}
            className={cn('flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm',
              highlightedIndex === index && 'bg-accent')}>
            {botGroup ? <BotAvatar avatar={botGroup.members.find(m => m.id === agent.id)?.avatar} className="size-6 rounded-md" />
              : <AgentAvatar agent={agent} size="sm" />}
            <span className="min-w-0 flex-1 truncate">{agent.name}</span>
            <span className="rounded bg-muted px-1.5 py-0.5 text-xs text-muted-foreground">{botGroup ? agent.id === 'everyone' ? '所有人' : 'Bot' : agent.adapterName}</span>
          </button>
        </Fragment>
      ))}
    </div>
  )
}
