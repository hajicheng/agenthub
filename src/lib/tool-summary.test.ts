import { describe, expect, it } from 'vitest'

import { describeToolGroup, formatDurationShort, formatElapsed, summarizeTool } from './tool-summary'

describe('summarizeTool', () => {
  it('summarizes fs_read with line range once finished', () => {
    const done = summarizeTool({ toolName: 'fs_read', args: { path: 'src/a.ts', startLine: 10, endLine: 80 }, state: 'success' })
    expect(done).toMatchObject({ icon: 'read', verb: '读取', target: 'src/a.ts', detail: 'L10-80', text: '读取 src/a.ts' })
    const running = summarizeTool({ toolName: 'fs_read', args: { path: 'src/a.ts' }, state: 'running' })
    expect(running.text).toBe('正在读取 src/a.ts')
    expect(running.detail).toBeUndefined()
  })

  it('summarizes writes and listings', () => {
    expect(summarizeTool({ toolName: 'fs_write', args: { path: 'a.md', content: 'x' }, state: 'success' }).text).toBe('写入 a.md')
    expect(summarizeTool({ toolName: 'fs_list', args: {}, state: 'running' }).text).toBe('正在浏览 .')
  })

  it('reports search hit counts', () => {
    const summary = summarizeTool({ toolName: 'fs_grep', args: { pattern: 'foo' }, state: 'success', result: { matches: [1, 2, 3] } })
    expect(summary).toMatchObject({ category: 'search', target: 'foo', detail: '命中 3 条' })
    expect(summarizeTool({ toolName: 'fs_glob', args: { pattern: '**/*.py' }, state: 'running', result: undefined }).detail).toBeUndefined()
  })

  it('truncates long bash commands to a single line', () => {
    const command = `echo ${'a'.repeat(100)}\nsecond line`
    const summary = summarizeTool({ toolName: 'bash', args: { command }, state: 'running' })
    expect(summary.category).toBe('command')
    expect(summary.target?.endsWith('…')).toBe(true)
    expect(summary.target).not.toContain('\n')
    expect(summary.verb).toBe('正在执行')
  })

  it('handles artifacts, attachments and agent tools', () => {
    expect(summarizeTool({ toolName: 'write_artifact', args: { title: '首页' }, state: 'success' }).text).toBe('创建产物 首页')
    expect(summarizeTool({ toolName: 'read_attachment', args: { attachmentId: 'att_1' }, state: 'success', result: { fileName: 'foo.png' } }).text).toBe('读取附件 foo.png')
    expect(summarizeTool({ toolName: 'wait_agent_run', args: {}, state: 'running' }).text).toBe('正在等待 Agent')
    const send = summarizeTool({
      toolName: 'send_to_agent', args: { agentId: 'ag_1' }, state: 'success',
      resolveAgentName: (id) => (id === 'ag_1' ? '设计师' : undefined),
    })
    expect(send.text).toBe('已发送消息给 设计师')
  })

  it('resolves MCP-prefixed and external tool names', () => {
    expect(summarizeTool({ toolName: 'mcp__agenthub__fs_read', args: { path: 'x' }, state: 'success' }).text).toBe('读取 x')
    expect(summarizeTool({ toolName: 'Read', args: { file_path: 'y.ts' }, state: 'success' }).text).toBe('读取 y.ts')
    expect(summarizeTool({ toolName: 'Edit', args: { file_path: 'y.ts' }, state: 'success' }).verb).toBe('编辑')
  })

  it('falls back to a generic call for unknown tools', () => {
    const summary = summarizeTool({ toolName: 'mcp__github__create_issue', args: {}, state: 'running' })
    expect(summary).toMatchObject({ icon: 'tool', category: 'other', verb: '正在调用' })
    expect(summarizeTool({ toolName: 'custom_tool', args: {}, state: 'error' }).text).toBe('调用 custom_tool')
  })
})

describe('describeToolGroup / formatElapsed', () => {
  it('counts categories in first-seen order', () => {
    expect(describeToolGroup(['read', 'read', 'search', 'read', 'command'])).toBe('读取 3 · 搜索 1 · 命令 1')
  })

  it('formats elapsed seconds as m:ss', () => {
    expect(formatElapsed(0)).toBe('0:00')
    expect(formatElapsed(8)).toBe('0:08')
    expect(formatElapsed(125)).toBe('2:05')
    expect(formatElapsed(-3)).toBe('0:00')
  })

  it('formats short durations', () => {
    expect(formatDurationShort(6)).toBe('6s')
    expect(formatDurationShort(125)).toBe('2m05s')
  })
})
