import type { MessageRow } from '@/db/schema'

type Entry = Pick<MessageRow, 'role' | 'agentId' | 'createdAt'>

export function grouped(a?: Entry, b?: Entry) {
  return !!a && !!b && a.role !== 'system' && a.role === b.role && a.agentId === b.agentId &&
    Math.abs(b.createdAt - a.createdAt) <= 5 * 60_000
}
