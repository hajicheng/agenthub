import { expect, it } from 'vitest'

import type { AgentRow } from '@/db/schema'
import { detectMentionTrigger, findMentions, mentionOptions } from './agent-mentions'

const agents = [
  { id: 'short', name: 'Claude', adapterName: 'mock', description: 'Review' },
  { id: 'long', name: 'Claude Code', adapterName: 'external', description: 'Developer' },
  { id: 'other', name: 'Codex', adapterName: 'external', description: 'Build' },
  { id: 'member', name: 'Codex', adapterName: 'custom', description: 'Local' },
] as AgentRow[]

it('detects a query at the cursor, excluding emails, newlines and overly long queries', () => {
  expect(detectMentionTrigger('a @Claude Co later', 12)).toEqual({ start: 2, query: 'Claude Co' })
  expect(detectMentionTrigger('a@b.com', 7)).toBeNull()
  expect(detectMentionTrigger('@a\nb', 4)).toBeNull()
  expect(detectMentionTrigger('@' + 'a'.repeat(41), 42)).toBeNull()
})

it('orders members first and filters across the agent metadata', () => {
  const options = (q: string) => mentionOptions(agents, ['member'], q).map(({ agent }) => agent.id)
  expect(options('codex')).toEqual(['member', 'other'])
  expect(options('DeVeloper')).toEqual(['long'])
  expect(options('EXTERNAL')).toEqual(['long', 'other'])
  expect(options('short')).toEqual(['short'])
  expect(options('unknown')).toEqual([])
})

it('matches whole names in text order and respects explicit choices and deletions', () => {
  const ids = (text: string, selected: AgentRow[] = []) =>
    findMentions(text, agents, ['member'], selected).map(({ agent }) => agent.id)
  expect(ids('@cLaUde CODE，下一步 @codex! a@Claude @CodexPlus')).toEqual(['long', 'member'])
  expect(ids('@Codex @Claude', [agents[0], agents[2]])).toEqual(['other', 'short'])
  expect(ids('removed', [agents[2]])).toEqual([])
})
