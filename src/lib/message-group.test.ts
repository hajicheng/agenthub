import { expect, test } from 'vitest'
import { grouped, visibleChatMessages } from './message-group'

test('hides automatic workflow receipts but keeps explicit commands and errors', () => {
  const user = (content: string) => ({ role: 'user' as const, runId: null, parts: [{ type: 'text' as const, content }] })
  const notice = { role: 'system' as const, runId: 'wr_123', parts: [
    { type: 'text' as const, content: '已启动工作流「测试」（运行 ID：`wr_123`）\n输入：你好' },
  ] }
  const prompt = user('你好')
  const command = user('/workflow 你好')
  const error = { ...notice, parts: [{ type: 'text' as const, content: '启动工作流失败' }] }
  expect(visibleChatMessages([prompt, notice, error])).toEqual([prompt, error])
  expect(visibleChatMessages([command, notice])).toEqual([command, notice])
})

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
