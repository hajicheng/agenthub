import type { ToolRunState } from '@/lib/tool-summary'

export interface BashResultPreview {
  output: string
  exitCode?: number | null
  truncated?: boolean
  timedOut?: boolean
}

export interface ToolCompletion {
  result: unknown
  isError: boolean
}

export function toolState(completion?: ToolCompletion): ToolRunState {
  return !completion ? 'running' : completion.isError ? 'error' : 'success'
}

export function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

export function extractCommand(value: unknown): string | null {
  if (!isPlainRecord(value)) return null
  for (const key of ['command', 'cmd']) {
    const command = value[key]
    if (typeof command === 'string' && command.trim()) return command
  }
  return null
}

export function omitCommand(value: unknown): unknown | null {
  if (!isPlainRecord(value)) return value
  const rest = { ...value }
  delete rest.command
  delete rest.cmd
  return Object.keys(rest).length > 0 ? rest : null
}

/** 中止或转后台的 Bash 结果需要在折叠态下依然可见 */
export function isBashAttentionResult(completion?: ToolCompletion): boolean {
  if (!completion || !isPlainRecord(completion.result)) return false
  return completion.result.aborted === true || completion.result.backgrounded === true
}

export function extractBashResult(value: unknown): BashResultPreview | null {
  if (!isPlainRecord(value)) return null
  const output = typeof value.output === 'string'
    ? value.output
    : [value.stdout, value.stderr].filter((item) => typeof item === 'string').join('\n')
  if (!output && typeof value.exitCode !== 'number') return null
  return {
    output,
    exitCode: typeof value.exitCode === 'number' || value.exitCode === null ? value.exitCode : undefined,
    truncated: typeof value.truncated === 'boolean' ? value.truncated : undefined,
    timedOut: typeof value.timedOut === 'boolean' ? value.timedOut : undefined,
  }
}

export function formatToolValue(value: unknown): string {
  if (typeof value === 'string') return value
  const json = JSON.stringify(value, null, 2)
  return json ?? String(value)
}
