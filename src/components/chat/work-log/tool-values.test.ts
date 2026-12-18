import { describe, expect, it } from 'vitest'

import { extractCommand, isBashAttentionResult, omitCommand } from './tool-values'

describe('tool-values helpers', () => {
  it('extracts and omits both command and cmd fields', () => {
    expect(extractCommand({ command: 'ls -la', cwd: '/tmp' })).toBe('ls -la')
    expect(omitCommand({ command: 'ls -la', cwd: '/tmp' })).toEqual({ cwd: '/tmp' })
    expect(extractCommand({ cmd: 'echo hi', timeout: 5 })).toBe('echo hi')
    expect(omitCommand({ cmd: 'echo hi', timeout: 5 })).toEqual({ timeout: 5 })
    expect(omitCommand({ cmd: 'echo hi' })).toBeNull()
  })

  it('detects aborted or backgrounded bash completions', () => {
    expect(isBashAttentionResult(undefined)).toBe(false)
    expect(isBashAttentionResult({ result: { exitCode: 0, output: 'ok' }, isError: false })).toBe(false)
    expect(isBashAttentionResult({ result: { aborted: true }, isError: false })).toBe(true)
    expect(isBashAttentionResult({ result: { backgrounded: true }, isError: false })).toBe(true)
  })
})
