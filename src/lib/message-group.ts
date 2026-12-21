import type { MessageRow } from '@/db/schema'

type Entry = Pick<MessageRow, 'role' | 'agentId' | 'botId' | 'createdAt'>

export function visibleChatMessages<T extends Pick<MessageRow, 'role' | 'runId' | 'parts'>>(messages: readonly T[]) {
  let explicitCommand = false
  return messages.filter((message) => {
    const first = message.parts[0]
    if (message.role === 'user') {
      explicitCommand = first?.type === 'text' && /^\s*\/workflow(?:\s|$)/i.test(first.content)
    }
    if (explicitCommand || message.role !== 'system' || !message.runId?.startsWith('wr_')) return true
    return !(message.parts.length === 1 && first?.type === 'text' &&
      first.content.startsWith('已启动工作流「') && first.content.includes('（运行 ID：`' + message.runId + '`）'))
  })
}

export function grouped(a?: Entry, b?: Entry) {
  return !!a && !!b && a.role !== 'system' && a.role === b.role && a.agentId === b.agentId && a.botId === b.botId &&
    Math.abs(b.createdAt - a.createdAt) <= 5 * 60_000
}
