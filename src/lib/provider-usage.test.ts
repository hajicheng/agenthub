import { describe, expect, it } from 'vitest'

import { formatResetCountdown, normalizeProviderQuota } from '@/lib/provider-usage'

describe('normalizeProviderQuota', () => {
  it('normalizes Codex account/rateLimits/read payload', () => {
    const now = Date.UTC(2026, 5, 1, 12, 0, 0)
    const result = normalizeProviderQuota({
      rateLimits: {
        planType: 'plus',
        primary: {
          usedPercent: 35,
          windowDurationMins: 300,
          resetsAt: Math.floor((now + 2 * 3600 * 1000) / 1000),
        },
        secondary: {
          usedPercent: 82.4,
          windowDurationMins: 10080,
          resetsAt: Math.floor((now + 3 * 86400 * 1000) / 1000),
        },
        credits: { hasCredits: true, unlimited: false, balance: '$12.50' },
      },
    })

    expect(result).not.toBeNull()
    expect(result?.planLabel).toBe('plus')
    expect(result?.creditsLabel).toBe('余额 $12.50')
    expect(result?.statusBadge).toEqual({ label: '接近上限', tone: 'warning' })
    expect(result?.windows).toHaveLength(2)
    expect(result?.windows[0]).toMatchObject({
      id: 'primary',
      label: '5 小时窗口',
      usedPercent: 35,
      status: 'ok',
    })
    expect(result?.windows[1]).toMatchObject({
      id: 'secondary',
      label: '7 天窗口',
      usedPercent: 82.4,
      status: 'warning',
    })
  })

  it('normalizes Claude Code CLI merged rateLimitsByType payload', () => {
    const result = normalizeProviderQuota({
      status: 'allowed_warning',
      rateLimitType: 'seven_day',
      utilization: 0.86,
      rateLimitsByType: {
        five_hour: { status: 'allowed', rateLimitType: 'five_hour', utilization: 0.25, resetsAt: 1760000000 },
        seven_day: { status: 'allowed_warning', rateLimitType: 'seven_day', utilization: 0.86, resetsAt: 1760500000 },
      },
    })

    expect(result).not.toBeNull()
    expect(result?.windows).toHaveLength(2)
    expect(result?.windows[0]).toMatchObject({ id: 'five_hour', label: '5 小时窗口', usedPercent: 25, status: 'ok' })
    expect(result?.windows[1]).toMatchObject({ id: 'seven_day', label: '7 天窗口', usedPercent: 86, status: 'warning' })
    expect(result?.statusBadge).toEqual({ label: '接近上限', tone: 'warning' })
  })

  it('normalizes Antigravity windows array', () => {
    const result = normalizeProviderQuota({
      windows: [
        { id: 'b1', group: 'Gemini', label: 'Pro', usedPercent: 100, resetsAt: '2026-06-02T00:00:00Z' },
      ],
      checkedAt: 1760000000000,
    })

    expect(result).not.toBeNull()
    expect(result?.windows).toHaveLength(1)
    expect(result?.windows[0]).toMatchObject({
      id: 'b1',
      label: 'Gemini · Pro',
      usedPercent: 100,
      status: 'limited',
    })
    expect(result?.statusBadge).toEqual({ label: '已达上限', tone: 'limited' })
  })

  it('normalizes OpenCode single window, Cursor rateLimited, and Pi snapshot', () => {
    const oc = normalizeProviderQuota({ window: { usedPercent: 12 } })
    expect(oc?.windows[0]).toMatchObject({ label: '当前窗口', usedPercent: 12, status: 'ok' })

    const cursor = normalizeProviderQuota({ rateLimited: true, code: 'RATE_LIMITED', message: 'Slow down' })
    expect(cursor?.statusBadge).toEqual({ label: '已限流', tone: 'limited' })
    expect(cursor?.notes).toEqual(['Slow down'])

    const pi = normalizeProviderQuota({ input: 1200, output: 300, cacheRead: 400 })
    expect(pi?.notes[0]).toContain('1,200')
    expect(pi?.notes[0]).toContain('300')

    expect(normalizeProviderQuota(null)).toBeNull()
    expect(normalizeProviderQuota({})).toBeNull()
  })
})

describe('formatResetCountdown', () => {
  it('formats minutes, hours, days, and past timestamps', () => {
    const base = Date.UTC(2026, 5, 1, 12, 0, 0)
    expect(formatResetCountdown(base - 1000, base)).toBe('即将重置')
    expect(formatResetCountdown(base + 25 * 60 * 1000, base)).toBe('25 分钟后重置')
    expect(formatResetCountdown(base + (2 * 60 + 15) * 60 * 1000, base)).toBe('2 小时 15 分钟后重置')
    expect(formatResetCountdown(base + (2 * 24 + 3) * 3600 * 1000, base)).toBe('2 天 3 小时后重置')
    expect(formatResetCountdown(null, base)).toBeNull()
  })
})
