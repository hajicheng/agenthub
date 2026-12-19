export interface NormalizedQuotaWindow {
  id: string
  label: string
  usedPercent: number | null
  resetsAt: number | null
  status?: 'ok' | 'warning' | 'limited'
  detail?: string
}

export interface NormalizedProviderQuota {
  windows: NormalizedQuotaWindow[]
  planLabel?: string
  creditsLabel?: string
  statusBadge?: { label: string; tone: 'ok' | 'warning' | 'limited' }
  notes: string[]
  checkedAt: number | null
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function toFiniteNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim()) {
    const parsed = Number(value)
    if (Number.isFinite(parsed)) return parsed
  }
  return null
}

function clampPercent(value: number): number {
  return Math.max(0, Math.min(100, Math.round(value * 10) / 10))
}

function parseTimestampMs(value: unknown): number | null {
  const num = toFiniteNumber(value)
  if (num !== null && num > 0) {
    // Unix seconds vs milliseconds
    return num < 10_000_000_000 ? Math.round(num * 1000) : Math.round(num)
  }
  if (typeof value === 'string' && value.trim()) {
    const parsed = Date.parse(value)
    if (Number.isFinite(parsed)) return parsed
  }
  return null
}

function formatWindowDuration(minutes: number | null, fallback: string): string {
  if (minutes === null || minutes <= 0) return fallback
  if (minutes >= 1440 && minutes % 1440 === 0) return `${minutes / 1440} 天窗口`
  if (minutes >= 60 && minutes % 60 === 0) return `${minutes / 60} 小时窗口`
  return `${minutes} 分钟窗口`
}

const RATE_LIMIT_TYPE_LABELS: Record<string, string> = {
  five_hour: '5 小时窗口',
  seven_day: '7 天窗口',
  seven_day_opus: '7 天 Opus',
  seven_day_sonnet: '7 天 Sonnet',
  seven_day_oauth_apps: '7 天 OAuth',
  overage: '超额配额',
}

function statusFromPercent(pct: number | null): 'ok' | 'warning' | 'limited' {
  if (pct === null) return 'ok'
  if (pct >= 100) return 'limited'
  if (pct >= 80) return 'warning'
  return 'ok'
}

function statusFromClaudeString(raw: unknown, pct: number | null): 'ok' | 'warning' | 'limited' {
  if (raw === 'rejected') return 'limited'
  if (raw === 'allowed_warning') return 'warning'
  return statusFromPercent(pct)
}

function parsePercentField(obj: Record<string, unknown>): number | null {
  const direct =
    toFiniteNumber(obj.usedPercent) ??
    toFiniteNumber(obj.used_percent) ??
    toFiniteNumber(obj.percentUsed)
  if (direct !== null) return clampPercent(direct)

  const util = toFiniteNumber(obj.utilization) ?? toFiniteNumber(obj.usageRatio)
  if (util !== null) {
    return clampPercent(util <= 1 ? util * 100 : util)
  }

  const remaining =
    toFiniteNumber(obj.remainingPercent) ??
    toFiniteNumber(obj.remaining_percent) ??
    toFiniteNumber(obj.remainingFraction) ??
    toFiniteNumber(obj.remaining_fraction)
  if (remaining !== null) {
    const used = remaining <= 1 ? (1 - remaining) * 100 : 100 - remaining
    return clampPercent(used)
  }

  return null
}

function parseCodexBucket(
  id: string,
  fallbackLabel: string,
  bucket: unknown,
): NormalizedQuotaWindow | null {
  if (!isRecord(bucket)) return null
  const usedPercent = parsePercentField(bucket)
  const mins =
    toFiniteNumber(bucket.windowDurationMins) ?? toFiniteNumber(bucket.window_duration_mins)
  const resetsAt = parseTimestampMs(bucket.resetsAt ?? bucket.resets_at ?? bucket.resetTime)
  if (usedPercent === null && resetsAt === null) return null
  return {
    id,
    label: formatWindowDuration(mins, fallbackLabel),
    usedPercent,
    resetsAt,
    status: statusFromPercent(usedPercent),
  }
}

function parseClaudeEntry(
  id: string,
  entry: Record<string, unknown>,
): NormalizedQuotaWindow | null {
  const usedPercent = parsePercentField(entry)
  const resetsAt = parseTimestampMs(entry.resetsAt ?? entry.resets_at)
  const rawType = typeof entry.rateLimitType === 'string' ? entry.rateLimitType : id
  const label = RATE_LIMIT_TYPE_LABELS[rawType] ?? rawType
  const status = statusFromClaudeString(entry.status, usedPercent)
  if (usedPercent === null && resetsAt === null && typeof entry.status !== 'string') return null
  return {
    id: rawType,
    label,
    usedPercent,
    resetsAt,
    status,
    detail:
      entry.status === 'rejected'
        ? '已触发限流'
        : entry.status === 'allowed_warning'
          ? '接近上限'
          : undefined,
  }
}

/** Normalize heterogeneous external provider quota/rate-limit payloads into renderable windows. */
export function normalizeProviderQuota(raw: unknown): NormalizedProviderQuota | null {
  if (!isRecord(raw)) return null

  const windows: NormalizedQuotaWindow[] = []
  const notes: string[] = []
  const checkedAt = parseTimestampMs(raw.checkedAt ?? raw.checked_at)
  let planLabel: string | undefined
  let creditsLabel: string | undefined
  let statusBadge: NormalizedProviderQuota['statusBadge']

  // 1. Unwrap nested `rateLimits` (Codex `account/rateLimits/read` or `account/rateLimits/updated`)
  const rateRoot = isRecord(raw.rateLimits) ? raw.rateLimits : raw

  if (typeof rateRoot.planType === 'string' && rateRoot.planType.trim()) {
    planLabel = rateRoot.planType.trim()
  } else if (typeof raw.tier === 'string' && raw.tier.trim()) {
    planLabel = raw.tier.trim()
  } else if (typeof raw.plan === 'string' && raw.plan.trim()) {
    planLabel = raw.plan.trim()
  }

  if (isRecord(rateRoot.credits)) {
    const c = rateRoot.credits
    if (c.unlimited === true) {
      creditsLabel = '无限额度'
    } else if (typeof c.balance === 'string' || typeof c.balance === 'number') {
      creditsLabel = `余额 ${c.balance}`
    } else if (c.hasCredits === true) {
      creditsLabel = '可用 Credits'
    }
  }

  // 2. Codex primary / secondary windows
  const primary = parseCodexBucket('primary', '主窗口', rateRoot.primary)
  if (primary) windows.push(primary)
  const secondary = parseCodexBucket('secondary', '次窗口', rateRoot.secondary)
  if (secondary) windows.push(secondary)

  // 3. Antigravity / OpenCode / generic `windows` array
  if (Array.isArray(raw.windows)) {
    raw.windows.forEach((item, idx) => {
      if (!isRecord(item)) return
      const usedPercent = parsePercentField(item)
      const resetsAt = parseTimestampMs(item.resetsAt ?? item.reset_time ?? item.resets_at)
      const group = typeof item.group === 'string' && item.group.trim() ? item.group.trim() : null
      const base =
        (typeof item.label === 'string' && item.label.trim()) ||
        (typeof item.name === 'string' && item.name.trim()) ||
        (typeof item.window === 'string' && item.window.trim()) ||
        `窗口 ${idx + 1}`
      const label = group && !base.includes(group) ? `${group} · ${base}` : base
      windows.push({
        id: String(item.id ?? `${label}-${idx}`),
        label,
        usedPercent,
        resetsAt,
        status: statusFromPercent(usedPercent),
      })
    })
  }

  // 4. OpenCode single `window` object
  if (isRecord(raw.window)) {
    const single = parseCodexBucket('window', '当前窗口', raw.window)
    if (single) windows.push(single)
  }

  // 5. Claude Code CLI merged `rateLimitsByType` or single `rateLimitType`
  if (isRecord(raw.rateLimitsByType)) {
    for (const [key, entry] of Object.entries(raw.rateLimitsByType)) {
      if (!isRecord(entry)) continue
      const parsed = parseClaudeEntry(key, entry)
      if (parsed) windows.push(parsed)
    }
  } else if (typeof raw.rateLimitType === 'string' || typeof raw.utilization === 'number') {
    const parsed = parseClaudeEntry('claude', raw)
    if (parsed) windows.push(parsed)
  }

  // 6. Cursor rate-limit error snapshot
  if (raw.rateLimited === true) {
    statusBadge = { label: '已限流', tone: 'limited' }
    const msg = typeof raw.message === 'string' ? raw.message.trim() : ''
    const code = typeof raw.code === 'string' ? raw.code.trim() : ''
    if (msg) notes.push(msg)
    else if (code) notes.push(`限流代码：${code}`)
  }

  // 7. Pi last-turn token snapshot (when provider records token usage instead of quota windows)
  const piIn = toFiniteNumber(raw.input)
  const piOut = toFiniteNumber(raw.output)
  if (windows.length === 0 && (piIn !== null || piOut !== null)) {
    const parts: string[] = []
    if (piIn !== null) parts.push(`输入 ${piIn.toLocaleString()}`)
    if (piOut !== null) parts.push(`输出 ${piOut.toLocaleString()}`)
    const piCache = toFiniteNumber(raw.cacheRead)
    if (piCache) parts.push(`缓存读 ${piCache.toLocaleString()}`)
    notes.push(`最近一轮：${parts.join(' · ')}`)
  }

  // Derive top status badge if not already set
  if (!statusBadge && windows.length > 0) {
    if (windows.some((w) => w.status === 'limited')) {
      statusBadge = { label: '已达上限', tone: 'limited' }
    } else if (windows.some((w) => w.status === 'warning')) {
      statusBadge = { label: '接近上限', tone: 'warning' }
    } else {
      statusBadge = { label: '正常', tone: 'ok' }
    }
  }

  if (windows.length === 0 && !planLabel && !creditsLabel && !statusBadge && notes.length === 0) {
    return null
  }

  return {
    windows,
    planLabel,
    creditsLabel,
    statusBadge,
    notes,
    checkedAt,
  }
}

export function formatResetCountdown(resetsAt: number | null, nowMs = Date.now()): string | null {
  if (!resetsAt || !Number.isFinite(resetsAt)) return null
  const diffSec = Math.round((resetsAt - nowMs) / 1000)
  if (diffSec <= 0) return '即将重置'
  const mins = Math.floor(diffSec / 60)
  const hours = Math.floor(mins / 60)
  const days = Math.floor(hours / 24)
  if (days >= 1) {
    const remHours = hours % 24
    return remHours > 0 ? `${days} 天 ${remHours} 小时后重置` : `${days} 天后重置`
  }
  if (hours >= 1) {
    const remMins = mins % 60
    return remMins > 0 ? `${hours} 小时 ${remMins} 分钟后重置` : `${hours} 小时后重置`
  }
  return `${Math.max(1, mins)} 分钟后重置`
}
