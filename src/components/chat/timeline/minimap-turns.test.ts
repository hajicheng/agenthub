import { describe, expect, it } from 'vitest'

import type { MessageRow } from '@/db/schema'

import { buildMinimapTurns } from './minimap-turns'

function msg(overrides: Partial<MessageRow> & Pick<MessageRow, 'id' | 'role'>): MessageRow {
  return {
    conversationId: 'c1',
    agentId: overrides.role === 'agent' ? 'ag_1' : null,
    parts: [],
    status: 'complete',
    mentionedAgentIds: [],
    parentMessageId: null,
    parentRunId: null,
    runId: null,
    usage: null,
    createdAt: 1000,
    ...overrides,
  }
}

describe('buildMinimapTurns', () => {
  it('pairs each user turn with its following top-level agent reply and bookmark flag', () => {
    const messages: MessageRow[] = [
      msg({ id: 'u1', role: 'user', parts: [{ type: 'text', content: '第一个问题' }], createdAt: 10 }),
      msg({ id: 'a1_child', role: 'agent', parentRunId: 'run_parent', parts: [{ type: 'text', content: '子任务细节' }] }),
      msg({ id: 'a1', role: 'agent', parts: [{ type: 'text', content: '第一个回答' }] }),
      msg({
        id: 'u2',
        role: 'user',
        parts: [{ type: 'image_attachment', attachmentId: 'att1', fileName: 'a.png', mimeType: 'image/png', size: 100 }],
        createdAt: 20,
      }),
      msg({ id: 'u3', role: 'user', parts: [{ type: 'text', content: '<quoted_selection source="x">quoted</quoted_selection>\n改写一下' }], createdAt: 30 }),
    ]

    const turns = buildMinimapTurns(messages, new Set(['u2']))
    expect(turns).toHaveLength(3)
    expect(turns[0]).toMatchObject({ id: 'u1', index: 1, userPreview: '第一个问题', agentPreview: '第一个回答', starred: false })
    expect(turns[1]).toMatchObject({ id: 'u2', index: 2, userPreview: '(图片消息)', agentPreview: undefined, starred: true })
    expect(turns[2]).toMatchObject({ id: 'u3', index: 3, userPreview: '改写一下', agentPreview: undefined, starred: false })
  })
})
