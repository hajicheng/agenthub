'use client'

import { ArrowUpRight, Loader2, RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { ProviderLogo, supportsProviderLogo } from '@/components/workflow/provider-logo'
import {
  fetchProviderInstances,
  fetchProviderInstanceUsage,
  fetchUsageSummary,
  type ProviderInstanceSummary,
  type UsageBucket,
  type UsageSummary,
} from '@/lib/api'
import {
  formatResetCountdown,
  normalizeProviderQuota,
  type NormalizedProviderQuota,
} from '@/lib/provider-usage'
import { cn } from '@/lib/utils'
import { useAppStore } from '@/stores/app-store'

type TimeWindow = 'today' | 'week' | 'allTime'
type BreakdownTab = 'model' | 'agent' | 'conversation'

interface ShareSegment {
  label: string
  value: number
  color: string
}

interface ProviderQuotaState {
  loading: boolean
  quota: NormalizedProviderQuota | null
  error: string | null
  queried: boolean
}

const LIVE_QUOTA_DRIVERS = new Set(['codex', 'antigravity', 'opencode'])

const WINDOW_OPTIONS: ReadonlyArray<{ value: TimeWindow; label: string }> = [
  { value: 'today', label: '今日' },
  { value: 'week', label: '本周' },
  { value: 'allTime', label: '全部' },
]

const BREAKDOWN_OPTIONS: ReadonlyArray<{ value: BreakdownTab; label: string }> = [
  { value: 'model', label: '模型' },
  { value: 'agent', label: 'Agent' },
  { value: 'conversation', label: '会话' },
]

const SERIES_COLORS = ['#346bf1', '#10b981', '#f59e0b', '#a855f7', '#ec4899', '#06b6d4']

export function UsageDashboard() {
  const [data, setData] = useState<UsageSummary | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [windowKey, setWindowKey] = useState<TimeWindow>('allTime')
  const [breakdown, setBreakdown] = useState<BreakdownTab>('model')
  const [providers, setProviders] = useState<ProviderInstanceSummary[]>([])
  const [quotas, setQuotas] = useState<Record<string, ProviderQuotaState>>({})
  const mountedRef = useRef(true)

  const setActiveConversation = useAppStore((s) => s.setActiveConversation)
  const setSidebarMode = useAppStore((s) => s.setSidebarMode)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  const loadProviderQuota = useCallback(async (instanceId: string) => {
    setQuotas((prev) => ({
      ...prev,
      [instanceId]: {
        loading: true,
        quota: prev[instanceId]?.quota ?? null,
        error: null,
        queried: prev[instanceId]?.queried ?? false,
      },
    }))
    try {
      const res = await fetchProviderInstanceUsage(instanceId)
      if (!mountedRef.current) return
      setQuotas((prev) => ({
        ...prev,
        [instanceId]: {
          loading: false,
          quota: normalizeProviderQuota(res.limits),
          error: null,
          queried: true,
        },
      }))
    } catch (err) {
      if (!mountedRef.current) return
      setQuotas((prev) => ({
        ...prev,
        [instanceId]: {
          loading: false,
          quota: prev[instanceId]?.quota ?? null,
          error: err instanceof Error ? err.message : String(err),
          queried: true,
        },
      }))
    }
  }, [])

  const reloadProviders = useCallback(async () => {
    try {
      const list = await fetchProviderInstances()
      if (!mountedRef.current) return
      setProviders(list)
      const queryable = list.filter((inst) => {
        if (!inst.enabled) return false
        const status = inst.lastSnapshot?.status
        return status !== 'not_installed' && status !== 'unauthenticated'
      })
      for (const inst of queryable) {
        void loadProviderQuota(inst.id)
      }
    } catch {
      // Provider management endpoint is loopback-only; ignore gracefully if unavailable.
    }
  }, [loadProviderQuota])

  const reload = useCallback(async () => {
    setLoading(true)
    setError(null)
    void reloadProviders()
    try {
      const summary = await fetchUsageSummary()
      if (!mountedRef.current) return
      setData(summary)
    } catch (err) {
      if (!mountedRef.current) return
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      if (mountedRef.current) setLoading(false)
    }
  }, [reloadProviders])

  useEffect(() => {
    void reload()
  }, [reload])

  const activeBucket: UsageBucket | null = useMemo(() => {
    if (!data) return null
    return data[windowKey]
  }, [data, windowKey])

  const tokenTypeSegments: ShareSegment[] = useMemo(() => {
    if (!activeBucket) return []
    return [
      { label: '输入', value: activeBucket.inputTokens, color: '#346bf1' },
      { label: '输出', value: activeBucket.outputTokens, color: '#10b981' },
      { label: '缓存读取', value: activeBucket.cacheReadTokens, color: '#a855f7' },
      { label: '缓存写入', value: activeBucket.cacheCreationTokens, color: '#f59e0b' },
    ]
  }, [activeBucket])

  const modelShareSegments: ShareSegment[] = useMemo(() => {
    if (!data || data.byModel.length === 0) return []
    const top = data.byModel.slice(0, 5)
    const restTotal = data.byModel.slice(5).reduce((sum, item) => sum + item.totalTokens, 0)
    const segments: ShareSegment[] = top.map((item, idx) => ({
      label: item.model,
      value: item.totalTokens,
      color: SERIES_COLORS[idx % SERIES_COLORS.length],
    }))
    if (restTotal > 0) {
      segments.push({ label: '其他模型', value: restTotal, color: '#71717a' })
    }
    return segments
  }, [data])

  const cacheHitRate = useMemo(() => {
    if (!activeBucket) return 0
    const denom =
      activeBucket.inputTokens + activeBucket.cacheReadTokens + activeBucket.cacheCreationTokens
    if (denom <= 0) return 0
    return activeBucket.cacheReadTokens / denom
  }, [activeBucket])

  const modelTotal = useMemo(
    () => (data ? data.byModel.reduce((s, m) => s + m.totalTokens, 0) : 0),
    [data],
  )
  const agentTotal = useMemo(
    () => (data ? data.byAgent.reduce((s, a) => s + a.totalTokens, 0) : 0),
    [data],
  )
  const convTotal = useMemo(
    () => (data ? data.topConversations.reduce((s, c) => s + c.totalTokens, 0) : 0),
    [data],
  )

  return (
    <main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background text-foreground">
      {/* 46px 顶栏（对齐 t3code WorkspacePageHeader，支持 Electron 拖拽与右侧窗口按钮留空） */}
      <header className="drag-region flex h-[var(--workspace-topbar-height)] shrink-0 items-center justify-between gap-4 border-b border-border/80 px-6 pr-36">
        <div className="no-drag flex items-center gap-2 text-sm font-medium text-foreground">
          <span>用量分析</span>
          {data && (
            <span className="text-xs font-normal text-muted-foreground tabular-nums">
              · {activeBucket?.runs ?? 0} 次运行
            </span>
          )}
        </div>

        <div className="no-drag flex items-center gap-2">
          {/* 时间窗口分段切换 */}
          <div
            role="tablist"
            aria-label="时间范围"
            className="inline-flex items-center rounded-lg border border-border bg-secondary/60 p-0.5 text-xs"
          >
            {WINDOW_OPTIONS.map((opt) => {
              const selected = windowKey === opt.value
              return (
                <button
                  key={opt.value}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  onClick={() => setWindowKey(opt.value)}
                  className={cn(
                    'rounded-md px-2.5 py-1 font-medium transition',
                    selected
                      ? 'bg-background text-foreground shadow-xs'
                      : 'text-muted-foreground hover:text-foreground',
                  )}
                >
                  {opt.label}
                </button>
              )
            })}
          </div>

          <button
            type="button"
            onClick={() => void reload()}
            disabled={loading}
            title="刷新用量数据"
            className="inline-flex size-7 items-center justify-center rounded-lg border border-border bg-background text-muted-foreground transition hover:bg-accent hover:text-foreground disabled:opacity-50"
          >
            <RefreshCw className={cn('size-3.5', loading && 'animate-spin')} />
          </button>
        </div>
      </header>

      <div className="min-h-0 flex-1 overflow-y-auto">
        {loading && !data ? (
          <div className="flex h-full items-center justify-center gap-2 text-xs text-muted-foreground">
            <Loader2 className="size-4 animate-spin" />
            正在加载用量数据…
          </div>
        ) : error ? (
          <div className="flex h-full flex-col items-center justify-center gap-3 p-6 text-center text-xs">
            <div className="text-destructive">{error}</div>
            <button
              type="button"
              onClick={() => void reload()}
              className="rounded-lg border border-border bg-card px-3 py-1.5 text-foreground transition hover:bg-accent"
            >
              重试
            </button>
          </div>
        ) : data && activeBucket ? (
          <div className="mx-auto flex w-full max-w-5xl flex-col gap-9 px-6 py-7">
            {/* 顶部时间窗口概览（对齐 t3code 主指标 + 三档对比） */}
            <section className="grid gap-6 border-b border-border/70 pb-7 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]">
              <div className="flex flex-col justify-between gap-2">
                <span className="text-xs text-muted-foreground">
                  {WINDOW_OPTIONS.find((o) => o.value === windowKey)?.label}总消耗 Tokens
                </span>
                <div className="text-3xl font-semibold tracking-tight text-foreground tabular-nums">
                  {formatTok(activeBucket.totalTokens)}
                </div>
                <p className="text-xs text-muted-foreground tabular-nums">
                  共 {activeBucket.runs} 次运行 · 输入 {formatTok(activeBucket.inputTokens)} · 输出{' '}
                  {formatTok(activeBucket.outputTokens)}
                </p>
              </div>

              <div className="grid grid-cols-3 gap-3">
                {WINDOW_OPTIONS.map((opt) => {
                  const bucket = data[opt.value]
                  const active = windowKey === opt.value
                  return (
                    <button
                      key={opt.value}
                      type="button"
                      onClick={() => setWindowKey(opt.value)}
                      className={cn(
                        'flex flex-col gap-1 rounded-xl border p-3.5 text-left transition',
                        active
                          ? 'border-foreground/20 bg-card'
                          : 'border-border/70 bg-transparent hover:bg-muted/40',
                      )}
                    >
                      <span className="text-xs text-muted-foreground">{opt.label}</span>
                      <span className="text-lg font-medium tracking-tight text-foreground tabular-nums">
                        {formatTok(bucket.totalTokens)}
                      </span>
                      <span className="text-[11px] text-muted-foreground tabular-nums">
                        {bucket.runs} runs
                      </span>
                    </button>
                  )
                })}
              </div>
            </section>

            {/* Totals 5 列指标条（复刻 t3code Totals section） */}
            <section className="flex flex-col gap-2.5">
              <h2 className="text-sm font-medium text-foreground">汇总指标</h2>
              <dl className="grid grid-cols-2 gap-x-6 gap-y-4 py-1 md:grid-cols-5">
                <Metric label="处理 Tokens" value={formatTok(activeBucket.totalTokens)} />
                <Metric label="输入 Tokens" value={formatTok(activeBucket.inputTokens)} />
                <Metric label="输出 Tokens" value={formatTok(activeBucket.outputTokens)} />
                <Metric label="缓存读取" value={formatTok(activeBucket.cacheReadTokens)} />
                <Metric label="缓存命中率" value={formatPercent(cacheHitRate)} />
              </dl>
            </section>

            {/* Share Bars（复刻 t3code UsageShareBar 双栏占比条） */}
            {(activeBucket.totalTokens > 0 || modelShareSegments.length > 0) && (
              <section className="grid gap-x-12 gap-y-8 lg:grid-cols-2">
                <UsageShareBar label="Token 构成" segments={tokenTypeSegments} />
                <UsageShareBar label="模型分布（全部）" segments={modelShareSegments} />
              </section>
            )}

            {/* Breakdown 明细表（复刻 t3code Breakdown 分段切换 + 细进度条表格） */}
            <section className="flex flex-col gap-3">
              <div className="flex items-center justify-between gap-3">
                <h2 className="text-sm font-medium text-foreground">明细分布</h2>
                <div
                  role="tablist"
                  aria-label="明细维度"
                  className="inline-flex items-center rounded-lg border border-border bg-secondary/60 p-0.5 text-xs"
                >
                  {BREAKDOWN_OPTIONS.map((opt) => {
                    const selected = breakdown === opt.value
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        role="tab"
                        aria-selected={selected}
                        onClick={() => setBreakdown(opt.value)}
                        className={cn(
                          'rounded-md px-2.5 py-1 font-medium transition',
                          selected
                            ? 'bg-background text-foreground shadow-xs'
                            : 'text-muted-foreground hover:text-foreground',
                        )}
                      >
                        {opt.label}
                      </button>
                    )
                  })}
                </div>
              </div>

              {breakdown === 'model' && (
                <BreakdownTable
                  emptyText="暂无模型用量数据"
                  nameHeading="Model"
                  rows={data.byModel.map((m, idx) => ({
                    key: m.model,
                    label: <code className="font-mono text-[13px]">{m.model}</code>,
                    runs: m.runs,
                    tokens: m.totalTokens,
                    share: modelTotal > 0 ? m.totalTokens / modelTotal : 0,
                    color: SERIES_COLORS[idx % SERIES_COLORS.length],
                  }))}
                />
              )}

              {breakdown === 'agent' && (
                <BreakdownTable
                  emptyText="暂无 Agent 用量数据"
                  nameHeading="Agent"
                  rows={data.byAgent.map((a, idx) => ({
                    key: a.agentId,
                    label: (
                      <span className="inline-flex items-center gap-2">
                        {a.driverKind && supportsProviderLogo(a.driverKind) && (
                          <ProviderLogo driverKind={a.driverKind} size={15} forceDark={false} />
                        )}
                        <span>{a.name}</span>
                        {a.driverKind && (
                          <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                            {a.driverKind}
                          </span>
                        )}
                      </span>
                    ),
                    runs: a.runs,
                    tokens: a.totalTokens,
                    share: agentTotal > 0 ? a.totalTokens / agentTotal : 0,
                    color: SERIES_COLORS[idx % SERIES_COLORS.length],
                  }))}
                />
              )}

              {breakdown === 'conversation' && (
                <BreakdownTable
                  emptyText="暂无会话用量数据"
                  nameHeading="会话"
                  rows={data.topConversations.map((c, idx) => ({
                    key: c.id,
                    label: (
                      <span className="inline-flex items-center gap-1.5">
                        <span className="truncate">{c.title}</span>
                        <ArrowUpRight className="size-3 shrink-0 text-muted-foreground" />
                      </span>
                    ),
                    runs: c.runs,
                    tokens: c.totalTokens,
                    share: convTotal > 0 ? c.totalTokens / convTotal : 0,
                    color: SERIES_COLORS[idx % SERIES_COLORS.length],
                    onClick: () => {
                      setActiveConversation(c.id)
                      setSidebarMode(useAppStore.getState().conversations[c.id]?.isBot ? 'bots' : 'conversations')
                    },
                  }))}
                />
              )}
            </section>

            {/* 外部 Agent 账号额度 / 限流状态（Codex / Claude Code CLI / Antigravity / OpenCode / Cursor / Muse / Pi / ACP） */}
            {providers.length > 0 && (
              <section className="flex flex-col gap-3 border-t border-border/70 pt-7">
                <div className="flex items-center justify-between gap-3">
                  <div className="flex items-baseline gap-2">
                    <h2 className="text-sm font-medium text-foreground">外部 Agent 账号额度</h2>
                    <span className="text-xs text-muted-foreground">
                      · {providers.length} 个实例
                    </span>
                  </div>
                  <button
                    type="button"
                    onClick={() => void reloadProviders()}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-background px-2.5 py-1 text-xs text-muted-foreground transition hover:bg-accent hover:text-foreground"
                  >
                    <RefreshCw className="size-3" />
                    刷新额度
                  </button>
                </div>

                <div className="grid gap-3 md:grid-cols-2">
                  {providers.map((inst) => (
                    <ProviderQuotaCard
                      key={inst.id}
                      instance={inst}
                      state={quotas[inst.id]}
                      onRefresh={() => void loadProviderQuota(inst.id)}
                    />
                  ))}
                </div>
              </section>
            )}
          </div>
        ) : null}
      </div>
    </main>
  )
}

function ProviderQuotaCard({
  instance,
  state,
  onRefresh,
}: {
  instance: ProviderInstanceSummary
  state?: ProviderQuotaState
  onRefresh: () => void
}) {
  const snapshotStatus = instance.lastSnapshot?.status
  const accountLabel = instance.lastSnapshot?.auth?.accountLabel
  const disabled = !instance.enabled
  const notInstalled = snapshotStatus === 'not_installed'
  const unauthenticated = snapshotStatus === 'unauthenticated'
  const canQuery = !disabled && !notInstalled && !unauthenticated

  const badge = (() => {
    if (disabled) return { label: '已停用', tone: 'muted' as const }
    if (notInstalled) return { label: '未安装', tone: 'muted' as const }
    if (unauthenticated) return { label: '未登录', tone: 'warning' as const }
    if (state?.quota?.statusBadge) return state.quota.statusBadge
    return null
  })()

  return (
    <div className="flex flex-col gap-3 rounded-xl border border-border/80 bg-card/50 p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2.5">
          <ProviderLogo
            driverKind={instance.driverKind}
            acpAgentId={instance.config?.acpAgentId}
            accentColor={instance.accentColor}
            size={18}
            forceDark={false}
          />
          <div className="min-w-0">
            <div className="flex items-center gap-1.5">
              <span className="truncate text-sm font-medium text-foreground">
                {instance.displayName}
              </span>
              <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                {instance.driverKind}
              </span>
            </div>
            {accountLabel && (
              <p className="truncate text-[11px] text-muted-foreground">{accountLabel}</p>
            )}
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          {badge && (
            <span
              className={cn(
                'rounded-full px-2 py-0.5 text-[10px] font-medium',
                badge.tone === 'limited' && 'bg-destructive/15 text-destructive',
                badge.tone === 'warning' && 'bg-amber-500/15 text-amber-600 dark:text-amber-400',
                badge.tone === 'ok' && 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400',
                badge.tone === 'muted' && 'bg-muted text-muted-foreground',
              )}
            >
              {badge.label}
            </span>
          )}
          {canQuery && (
            <button
              type="button"
              onClick={onRefresh}
              disabled={state?.loading}
              title="刷新此账号额度"
              className="inline-flex size-6 items-center justify-center rounded-md border border-border/80 bg-background text-muted-foreground transition hover:bg-accent hover:text-foreground disabled:opacity-50"
            >
              <RefreshCw className={cn('size-3', state?.loading && 'animate-spin')} />
            </button>
          )}
        </div>
      </div>

      {disabled ? (
        <p className="text-xs text-muted-foreground">实例已停用</p>
      ) : notInstalled ? (
        <p className="text-xs text-muted-foreground">本机未检测到该 CLI，请在设置中检查安装路径</p>
      ) : unauthenticated ? (
        <p className="text-xs text-muted-foreground">尚未登录，请在「设置 → 本机 Agent」完成认证</p>
      ) : state?.loading && !state.quota ? (
        <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <Loader2 className="size-3.5 animate-spin" />
          正在读取账号额度…
        </div>
      ) : state?.error && !state.quota ? (
        <p className="text-xs text-muted-foreground" title={state.error}>
          暂无法读取账号额度（{state.error}）
        </p>
      ) : state?.quota ? (
        <div className="flex flex-col gap-2.5">
          {(state.quota.planLabel || state.quota.creditsLabel) && (
            <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
              {state.quota.planLabel && (
                <span className="rounded bg-secondary px-1.5 py-0.5 text-foreground">
                  套餐：{state.quota.planLabel}
                </span>
              )}
              {state.quota.creditsLabel && (
                <span className="rounded bg-secondary px-1.5 py-0.5 text-foreground">
                  {state.quota.creditsLabel}
                </span>
              )}
            </div>
          )}

          {state.quota.windows.length > 0 && (
            <div className="flex flex-col gap-2">
              {state.quota.windows.map((win) => {
                const resetText = formatResetCountdown(win.resetsAt)
                const barTone =
                  win.status === 'limited'
                    ? 'bg-destructive'
                    : win.status === 'warning'
                      ? 'bg-amber-500'
                      : 'bg-emerald-500'
                return (
                  <div key={win.id} className="flex flex-col gap-1">
                    <div className="flex items-baseline justify-between gap-2 text-xs">
                      <span className="truncate text-foreground">{win.label}</span>
                      <span className="shrink-0 text-[11px] text-muted-foreground tabular-nums">
                        {win.usedPercent !== null
                          ? `已用 ${win.usedPercent}%`
                          : (win.detail ?? '正常')}
                        {resetText ? ` · ${resetText}` : ''}
                      </span>
                    </div>
                    {win.usedPercent !== null && (
                      <div className="h-1.5 w-full overflow-hidden rounded-full bg-secondary">
                        <div
                          className={cn('h-full rounded-full transition-all', barTone)}
                          style={{ width: `${Math.max(2, Math.min(100, win.usedPercent))}%` }}
                        />
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}

          {state.quota.notes.length > 0 && (
            <ul className="space-y-0.5 text-xs text-muted-foreground">
              {state.quota.notes.map((note, idx) => (
                <li key={idx}>{note}</li>
              ))}
            </ul>
          )}
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">
          {LIVE_QUOTA_DRIVERS.has(instance.driverKind)
            ? '当前未返回账号配额数据'
            : '暂无配额快照，发起一次该 Agent 对话后会自动捕获限流与额度信息'}
        </p>
      )}
    </div>
  )
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex flex-col gap-1">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="text-lg font-medium tracking-tight text-foreground tabular-nums">{value}</dd>
    </div>
  )
}

function UsageShareBar({ label, segments }: { label: string; segments: ShareSegment[] }) {
  const visible = segments.filter((s) => s.value > 0)
  const total = visible.reduce((sum, s) => sum + s.value, 0)
  if (total <= 0) return null

  return (
    <div className="flex min-w-0 flex-col gap-2.5">
      <div className="flex items-baseline justify-between gap-3">
        <h3 className="text-sm font-medium text-foreground">{label}</h3>
        <span className="text-xs text-muted-foreground tabular-nums">{formatTok(total)}</span>
      </div>
      <div aria-hidden className="flex h-2 gap-0.5">
        {visible.map((segment) => (
          <div
            key={segment.label}
            title={`${segment.label} · ${formatTok(segment.value)} · ${formatPercent(segment.value / total)}`}
            className="h-full min-w-1 rounded-xs first:rounded-l-full last:rounded-r-full"
            style={{
              flex: `${segment.value} 1 0`,
              backgroundColor: segment.color,
            }}
          />
        ))}
      </div>
      <ul aria-label={label} className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
        {visible.map((segment) => (
          <li key={segment.label} className="flex items-center gap-1.5">
            <span
              aria-hidden
              className="size-2 rounded-xs"
              style={{ backgroundColor: segment.color }}
            />
            <span className="text-muted-foreground">{segment.label}</span>
            <span className="text-foreground tabular-nums">{formatTok(segment.value)}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

interface BreakdownRowItem {
  key: string
  label: React.ReactNode
  runs: number
  tokens: number
  share: number
  color: string
  onClick?: () => void
}

function BreakdownTable({
  nameHeading,
  emptyText,
  rows,
}: {
  nameHeading: string
  emptyText: string
  rows: BreakdownRowItem[]
}) {
  const peak = rows.reduce((max, r) => Math.max(max, r.tokens), 0)

  return (
    <table className="w-full text-sm">
      <thead>
        <tr className="border-b border-border text-right text-xs text-muted-foreground">
          <th className="py-2 pr-3 pl-2 text-left font-normal">#</th>
          <th className="w-full py-2 text-left font-normal">{nameHeading}</th>
          <th className="py-2 pl-6 font-normal">运行</th>
          <th className="hidden py-2 pl-6 font-normal sm:table-cell">占比</th>
          <th className="py-2 pr-2 pl-6 font-normal">Tokens</th>
        </tr>
      </thead>
      <tbody>
        {rows.length === 0 ? (
          <tr>
            <td colSpan={5} className="py-8 text-center text-xs text-muted-foreground">
              {emptyText}
            </td>
          </tr>
        ) : (
          rows.map((row, index) => {
            const hasBar = row.tokens > 0 && peak > 0
            return (
              <tr
                key={row.key}
                onClick={row.onClick}
                className={cn(
                  'border-b border-border/50 text-right whitespace-nowrap text-muted-foreground tabular-nums transition-colors hover:bg-muted/50',
                  row.onClick && 'cursor-pointer',
                )}
              >
                <td className="py-2.5 pr-3 pl-2 text-left text-xs">{index + 1}</td>
                <td className="py-2.5 text-left whitespace-normal">
                  <div className="text-foreground">{row.label}</div>
                  {hasBar && (
                    <div aria-hidden className="mt-1.5 h-0.5 max-w-48">
                      <div
                        className="h-full rounded-full"
                        style={{
                          width: `max(0.5rem, ${(row.tokens / peak) * 100}%)`,
                          backgroundColor: row.color,
                        }}
                      />
                    </div>
                  )}
                </td>
                <td className="py-2.5 pl-6 text-foreground">{row.runs}</td>
                <td className="hidden py-2.5 pl-6 sm:table-cell">{formatPercent(row.share)}</td>
                <td className="py-2.5 pr-2 pl-6 text-foreground">{formatTok(row.tokens)}</td>
              </tr>
            )
          })
        )}
      </tbody>
    </table>
  )
}

function formatTok(n: number): string {
  if (n < 1000) return `${n}`
  if (n < 1_000_000) return `${(n / 1000).toFixed(1)}k`
  return `${(n / 1_000_000).toFixed(2)}M`
}

function formatPercent(ratio: number): string {
  if (!Number.isFinite(ratio) || ratio <= 0) return '0%'
  const pct = ratio * 100
  if (pct < 0.1) return '<0.1%'
  return `${pct < 10 ? pct.toFixed(1) : Math.round(pct)}%`
}
