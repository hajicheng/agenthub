'use client'

import { useEffect, useState } from 'react'
import { z } from 'zod'

import { Button } from '@/components/ui/button'
import { fetchWorkflowProviders, probeWorkflowProvider, workflowRequest } from '@/lib/ws/workflow-ws-service'
import { useWorkflowStore } from '@/stores/workflow-store'

const DRIVER_NAMES = {
  codex: 'Codex', 'claude-code-cli': 'Claude Code', workbuddy: 'WorkBuddy', 'deepseek-harness': 'DeepSeek Harness',
  opencode: 'OpenCode', cursor: 'Cursor', pi: 'Pi', muse: 'Muse', antigravity: 'Antigravity',
  fx: 'Fx', kiro: 'Kiro', 'acp-registry': 'ACP Registry',
}

type ProviderResponse = Awaited<ReturnType<typeof fetchWorkflowProviders>>
type Provider = ProviderResponse['instances'][number]
type DetectedDriver = ProviderResponse['detectedDrivers'][number]

function providerStatusText(item: Provider): string {
  const status = item.lastSnapshot?.status
  const count = item.lastSnapshot?.models.length ?? 0
  if (status === 'ready') return count > 0 ? `已就绪 · ${count} 个模型` : '已就绪'
  if (status === 'unauthenticated') return '待认证'
  if (status === 'not_installed') return '未安装'
  if (status === 'incompatible') return '版本不兼容'
  if (status === 'error') return '探测异常'
  return '未探测'
}

function providerModeText(item: Provider): string {
  if (item.hasApiKey) return '独立 API Key'
  return (item.config?.homeMode ?? 'inherit_user') === 'isolated' ? '独立隔离' : '复用本机登录态'
}

export function WorkflowProviderSettings() {
  const [instances, setInstances] = useState<Provider[]>([])
  const [detectedDrivers, setDetectedDrivers] = useState<DetectedDriver[]>([])
  const [driver, setDriver] = useState<keyof typeof DRIVER_NAMES>('codex')
  const [name, setName] = useState('')
  const [path, setPath] = useState('')
  const [isolated, setIsolated] = useState(false)
  const [apiKey, setApiKey] = useState('')
  const [registryId, setRegistryId] = useState('')
  const [registryCommand, setRegistryCommand] = useState('')
  const [busy, setBusy] = useState(false)
  const [probingId, setProbingId] = useState<string | null>(null)
  const [addingDriver, setAddingDriver] = useState<string | null>(null)
  const [error, setError] = useState('')

  async function reload() {
    const next = await fetchWorkflowProviders({ includeDetected: true })
    setInstances(next.instances)
    setDetectedDrivers(next.detectedDrivers)
    if (useWorkflowStore.getState().runtime) {
      void useWorkflowStore.getState().refreshProviderCatalog().catch(() => {})
    }
  }

  useEffect(() => {
    let active = true
    void fetchWorkflowProviders({ includeDetected: true }).then(({ instances, detectedDrivers }) => {
      if (active) {
        setInstances(instances)
        setDetectedDrivers(detectedDrivers)
      }
    }).catch((cause) => { if (active) setError(String(cause)) })
    return () => { active = false }
  }, [])

  async function quickAddDetected(entry: DetectedDriver) {
    setAddingDriver(entry.driverKind)
    setError('')
    try {
      const created = await workflowRequest('/api/providers/instances', {
        method: 'POST',
        body: JSON.stringify({
          driverKind: entry.driverKind,
          displayName: entry.displayName,
          config: { homeMode: 'inherit_user' },
        }),
      })
      const parsed = z.object({ instance: z.object({ id: z.string() }) }).safeParse(created)
      if (parsed.success) {
        await probeWorkflowProvider(parsed.data.instance.id).catch(() => {})
      }
      await reload()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setAddingDriver(null)
    }
  }

  async function probeInstance(id: string) {
    setProbingId(id)
    setError('')
    try {
      await probeWorkflowProvider(id)
      await reload()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setProbingId(null)
    }
  }

  async function toggleHomeMode(item: Provider) {
    setBusy(true)
    setError('')
    try {
      const nextMode = (item.config?.homeMode ?? 'inherit_user') === 'isolated' ? 'inherit_user' : 'isolated'
      await workflowRequest(`/api/providers/instances/${encodeURIComponent(item.id)}`, {
        method: 'PATCH',
        body: JSON.stringify({ config: { ...(item.config ?? {}), homeMode: nextMode } }),
      })
      if (item.enabled) {
        await probeWorkflowProvider(item.id).catch(() => {})
      }
      await reload()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }

  async function save(provider?: Provider) {
    setBusy(true)
    setError('')
    try {
      if (provider) {
        await workflowRequest(`/api/providers/instances/${encodeURIComponent(provider.id)}`, {
          method: 'PATCH', body: JSON.stringify({ enabled: !provider.enabled }),
        })
      } else {
        const created = await workflowRequest('/api/providers/instances', { method: 'POST', body: JSON.stringify({
          driverKind: driver, displayName: name.trim() || DRIVER_NAMES[driver],
          ...(apiKey.trim() ? { apiKey: apiKey.trim() } : {}),
          config: {
            homeMode: isolated ? 'isolated' : 'inherit_user',
            ...(path.trim() ? { binaryPath: path.trim() } : {}),
            ...(driver === 'acp-registry' ? { acpAgentId: registryId.trim(), acpCommand: registryCommand.trim() } : {}),
          },
        }) })
        const parsed = z.object({ instance: z.object({ id: z.string() }) }).safeParse(created)
        setName('')
        setPath('')
        setIsolated(false)
        setApiKey('')
        setRegistryId('')
        setRegistryCommand('')
        if (parsed.success) {
          await probeWorkflowProvider(parsed.data.instance.id).catch(() => {})
        }
      }
      await reload()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }

  const unconfiguredDetected = detectedDrivers.filter(
    (entry) => !instances.some((item) => item.driverKind === entry.driverKind),
  )
  const workBuddyPath = detectedDrivers.find((entry) => entry.driverKind === 'workbuddy')?.binaryPath

  return <div className="grid gap-4 text-sm">
    {instances.length > 0 && <ul className="grid gap-2">
      {instances.map((item) => {
        const isIsolated = (item.config?.homeMode ?? 'inherit_user') === 'isolated'
        const isProbing = probingId === item.id
        const itemDisabled = busy || isProbing || addingDriver !== null
        return <li key={item.id} className="grid gap-2 rounded-lg border px-3 py-2">
          <div className="flex items-center justify-between gap-2">
            <div className="min-w-0">
              <div className="truncate font-medium">{item.displayName}</div>
              <div className="truncate text-xs text-muted-foreground">
                {providerStatusText(item)} · {providerModeText(item)}
              </div>
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              {item.enabled && <Button type="button" variant="outline" size="sm" disabled={itemDisabled}
                onClick={() => void probeInstance(item.id)}>{isProbing ? '探测中…' : '探测'}</Button>}
              {!item.hasApiKey && <Button type="button" variant="outline" size="sm" disabled={itemDisabled}
                onClick={() => void toggleHomeMode(item)}>{isIsolated ? '复用本机' : '切到隔离'}</Button>}
              <Button type="button" variant="outline" size="sm" disabled={itemDisabled}
                onClick={() => void save(item)}>{item.enabled ? '停用' : '启用'}</Button>
            </div>
          </div>
          {item.lastSnapshot?.statusMessage && item.lastSnapshot.status !== 'ready' && (
            <p className="text-xs text-amber-600 dark:text-amber-300">{item.lastSnapshot.statusMessage}</p>
          )}
          {item.driverKind === 'workbuddy' && item.lastSnapshot?.status === 'unauthenticated' &&
            !item.hasApiKey && !isIsolated && (
              <p className="break-all text-xs text-muted-foreground">
                在终端运行 <code className="select-all">{String(item.config?.binaryPath || workBuddyPath || 'codebuddy')}</code>
                {' '}并完成登录，然后点击「探测」。
              </p>
            )}
        </li>
      })}
    </ul>}
    {unconfiguredDetected.length > 0 && <section className="grid gap-2 rounded-lg border border-dashed p-3">
      <div className="text-xs font-medium text-muted-foreground">本机已检测到以下 CLI（可一键添加）</div>
      <ul className="grid gap-1.5">
        {unconfiguredDetected.map((entry) => {
          const isAdding = addingDriver === entry.driverKind
          return <li key={entry.driverKind} className="flex items-center justify-between gap-2 rounded-md bg-muted/40 px-2.5 py-1.5">
            <div className="min-w-0">
              <div className="truncate text-xs font-medium">{entry.displayName}</div>
              <div className="truncate font-mono text-[11px] text-muted-foreground">{entry.binaryPath}</div>
            </div>
            <Button type="button" variant="secondary" size="sm" disabled={busy || addingDriver !== null}
              onClick={() => void quickAddDetected(entry)}>
              {isAdding ? '添加并探测中…' : '一键添加'}
            </Button>
          </li>
        })}
      </ul>
    </section>}
    <form className="grid gap-2 rounded-lg border p-3" onSubmit={(event) => { event.preventDefault(); void save() }}>
      <label className="grid gap-1">本机驱动<select className="rounded-md border bg-background px-2 py-1.5" value={driver}
        onChange={(event) => setDriver(event.target.value as keyof typeof DRIVER_NAMES)}>
        {Object.entries(DRIVER_NAMES).map(([kind, label]) => <option key={kind} value={kind}>{label}</option>)}
      </select></label>
      <label className="grid gap-1">显示名称<input className="rounded-md border px-2 py-1.5"
        maxLength={128} placeholder={DRIVER_NAMES[driver]} value={name} onChange={(event) => setName(event.target.value)} /></label>
      {driver === 'acp-registry' ? <>
        <label className="grid gap-1">ACP Agent ID<input className="rounded-md border px-2 py-1.5"
          required value={registryId} onChange={(event) => setRegistryId(event.target.value)} /></label>
        <label className="grid gap-1">ACP 可执行文件路径<input className="rounded-md border px-2 py-1.5"
          required value={registryCommand} onChange={(event) => setRegistryCommand(event.target.value)} /></label>
      </> : <label className="grid gap-1">可执行文件路径<input className="rounded-md border px-2 py-1.5"
        placeholder="留空时使用系统 PATH" value={path} onChange={(event) => setPath(event.target.value)} /></label>}
      {driver === 'workbuddy' && (
        <p className="text-xs text-muted-foreground">
          使用 WorkBuddy Code CLI。请在终端运行 codebuddy 登录，或在高级选项填写 API Key。
          {workBuddyPath ? '已检测到 CLI，路径可留空。' : '请安装 @tencent-ai/codebuddy-code 或填写 CLI 路径，勿选择桌面应用。'}
        </p>
      )}
      <details className="text-xs text-muted-foreground">
        <summary className="cursor-pointer select-none py-1">高级选项（多账号 / 独立 API Key）</summary>
        <div className="mt-2 grid gap-2 text-foreground">
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={isolated} onChange={(event) => setIsolated(event.target.checked)} />
            使用独立隔离目录（不复用本机 CLI 登录态）
          </label>
          <label className="grid gap-1">实例独立 API Key（可选，填写后自动隔离本机登录态）
            <input type="password" autoComplete="off" className="rounded-md border px-2 py-1.5 font-mono text-xs"
              placeholder="留空则直接复用本机登录态" value={apiKey} onChange={(event) => setApiKey(event.target.value)} />
          </label>
        </div>
      </details>
      <Button type="submit" disabled={busy} className="justify-self-start">
        {busy ? '添加并探测中…' : '添加 Provider'}
      </Button>
    </form>
    {error && <p role="alert" className="text-destructive">{error}</p>}
  </div>
}
