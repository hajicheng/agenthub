export type UsageTotals = Record<string, number>

export interface NodeStats {
  durationMs: number
  usage: UsageTotals
  fallback?: string
  retries?: number
}

export function formatDuration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)}ms`
  const seconds = ms / 1000
  return seconds < 60 ? `${seconds.toFixed(1)}s` : `${Math.floor(seconds / 60)}m${Math.round(seconds % 60)}s`
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function numbers(value: unknown): UsageTotals {
  if (!isRecord(value)) return {}
  return Object.fromEntries(Object.entries(value).filter((entry): entry is [string, number] => typeof entry[1] === 'number'))
}

/** Total tokens from a usage record: prefers an explicit total, otherwise sums input/output style keys. */
export function totalTokens(usage: UsageTotals): number {
  const explicit = usage.totalTokens ?? usage.total_tokens
  if (typeof explicit === 'number') return explicit
  return Object.entries(usage).filter(([key]) => /token/i.test(key)).reduce((sum, [, value]) => sum + value, 0)
}

export function formatStats(durationMs: number, usage: UsageTotals): string {
  const tokens = totalTokens(usage)
  return [`耗时 ${formatDuration(durationMs)}`, tokens ? `${tokens.toLocaleString()} tokens` : ''].filter(Boolean).join(' · ')
}

export function parseNodeStats(outputJson: string | null | undefined): NodeStats | null {
  if (!outputJson) return null
  let output: unknown
  try {
    output = JSON.parse(outputJson)
  } catch {
    return null
  }
  if (!isRecord(output) || typeof output.durationMs !== 'number') return null
  const fallback = isRecord(output.fallback) && typeof output.fallback.to === 'string' ? output.fallback.to : undefined
  return {
    durationMs: output.durationMs,
    usage: numbers(output.usage),
    fallback,
    retries: typeof output.schemaRetries === 'number' ? output.schemaRetries : undefined,
  }
}
