import { expect, test } from 'vitest'
import { grouped } from './message-group'

test('groups adjacent messages for five minutes by author, except system messages', () => {
  const entry = { role: 'agent', agentId: 'a', createdAt: 1 } as const
  expect(grouped(entry, { ...entry, createdAt: 300001 })).toBe(true)
  expect(grouped(entry, { ...entry, createdAt: 300002 })).toBe(false)
  expect(grouped(entry, { ...entry, agentId: 'b' })).toBe(false)
  const user = { ...entry, role: 'user', agentId: null } as const
  expect(grouped(entry, user)).toBe(false)
  expect(grouped(user, user)).toBe(true)
  const system = { ...user, role: 'system' } as const
  expect(grouped(user, system)).toBe(false)
  expect(grouped(system, system)).toBe(false)
})
