import type { AgentRow } from '@/db/schema'

export type Mention = Pick<AgentRow, 'id' | 'name'>

export function detectMentionTrigger(text: string, cursor: number) {
  const before = text.slice(0, cursor)
  const start = before.lastIndexOf('@')
  if (start < 0 || (start > 0 && !/\s/.test(before[start - 1]))) return null
  const query = before.slice(start + 1)
  if (query.length > 40 || /[\r\n]/.test(query)) return null
  return { start, query }
}

export function mentionOptions(agents: AgentRow[], members: string[], query: string) {
  const term = query.toLowerCase()
  const ids = new Set(members)
  return agents.filter((agent) => [agent.name, agent.id, agent.adapterName, agent.description]
    .some((value) => value?.toLowerCase().includes(term)))
    .map((agent) => ({ agent, member: ids.has(agent.id) }))
    .sort((a, b) => Number(b.member) - Number(a.member) || a.agent.name.localeCompare(b.agent.name))
}

export function findMentions(text: string, agents: Mention[], members: string[] = [], selected: Mention[] = []) {
  if (!text.includes('@')) return []
  const ids = new Set(members)
  const preferred = new Set(selected.map((item) => item.id))
  const candidates = agents.slice().sort((a, b) =>
    Number(preferred.has(b.id)) - Number(preferred.has(a.id))
    || Number(ids.has(b.id)) - Number(ids.has(a.id))
    || b.name.length - a.name.length || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))
  const matches: { agent: Mention; start: number; end: number }[] = []
  let end = 0
  for (const match of text.matchAll(/(?<!\S)@/g)) {
    const start = match.index
    if (start < end) continue
    for (const agent of candidates) {
      const stop = start + 1 + agent.name.length
      if (!agent.name || text.slice(start + 1, stop).toLowerCase() !== agent.name.toLowerCase()) continue
      if (stop < text.length && !/[\s,.!?;:，。！？；：、…（）()【】\[\]{}<>《》“”‘’"']/.test(text[stop])) continue
      end = stop
      matches.push({ agent, start, end })
      break
    }
  }
  return matches
}
