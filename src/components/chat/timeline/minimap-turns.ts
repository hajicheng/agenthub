import type { MessageRow } from '@/db/schema'

export interface MinimapTurn {
  id: string
  index: number
  userPreview: string
  agentPreview?: string
  starred: boolean
  createdAt: number
}

function summarizeMessage(message: MessageRow, maxChars: number): string {
  const text = message.parts
    .filter((p): p is Extract<MessageRow['parts'][number], { type: 'text' }> => p.type === 'text')
    .map((p) => p.content)
    .join(' ')
    .replace(/<quoted_selection[^>]*>[\s\S]*?<\/quoted_selection>/g, '')
    .replace(/\s+/g, ' ')
    .trim()

  if (text) return text.length > maxChars ? `${text.slice(0, maxChars)}…` : text
  if (message.parts.some((p) => p.type === 'image_attachment')) return '(图片消息)'
  if (message.parts.some((p) => p.type === 'file_attachment')) return '(附件消息)'
  if (message.parts.some((p) => p.type === 'artifact_ref')) return '(产物回复)'
  return '(空)'
}

/** 将会话消息折叠为「用户提问 + 紧随 Agent 回答摘要」的轮次数组，供左侧时间线小地图使用 */
export function buildMinimapTurns(
  messages: MessageRow[],
  bookmarkedIds: ReadonlySet<string>,
): MinimapTurn[] {
  const turns: MinimapTurn[] = []

  for (let i = 0; i < messages.length; i++) {
    const message = messages[i]
    if (message.role !== 'user') continue

    let agentPreview: string | undefined
    for (let j = i + 1; j < messages.length; j++) {
      const next = messages[j]
      if (next.role === 'user') break
      if (next.role === 'agent' && !next.parentRunId) {
        const preview = summarizeMessage(next, 100)
        if (preview !== '(空)') {
          agentPreview = preview
          break
        }
      }
    }

    turns.push({
      id: message.id,
      index: turns.length + 1,
      userPreview: summarizeMessage(message, 80),
      agentPreview,
      starred: bookmarkedIds.has(message.id),
      createdAt: message.createdAt,
    })
  }

  return turns
}
