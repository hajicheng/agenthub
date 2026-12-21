'use client'

import {
  AlertTriangle,
  Check,
  ChevronDown,
  Clipboard,
  Eye,
  EyeOff,
  FolderUp,
  Info,
  KeyRound,
  Loader2,
  Monitor,
  Network,
  Power,
  RotateCw,
  Settings as SettingsIcon,
  Smartphone,
} from 'lucide-react'
import { useEffect, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import { WorkflowProviderSettings } from '@/components/workflow/workflow-provider-settings'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import type { CompactionConfig, GuardrailsConfig } from '@/shared/types'
import { AGENT_BUILDER_PROVIDER_DEFAULTS } from '@/shared/agent-builder-config'
import { useAppStore } from '@/stores/app-store'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import type { AppSettingsRow } from '@/db/schema'
import {
  fetchAppSettings,
  fetchConnectionHints,
  regenerateMobileDeviceToken,
  updateAppSettings,
  type AppSettingsPatchBody,
  type ConnectionHint,
} from '@/lib/api'
import { subscribeUiCommand } from '@/lib/ui-command-events'

interface SettingsForm {
  anthropicApiKey: string
  anthropicBaseUrl: string
  openaiApiKey: string
  deepseekApiKey: string
  arkApiKey: string
  companionMode: 'off' | 'lan' | 'tailnet'
  mobileDeviceToken: string
  deploymentPublishEnabled: boolean
  deploymentPublishDir: string
  deploymentPublicBaseUrl: string
  guardrailsConfig: GuardrailsConfig
  workflowAgentLimit: number
}

const defaultCompaction: CompactionConfig = {
  provider: 'inherit', model: null, thresholdPercent: 75, maxTokens: 4000, fallbackLocal: true,
}

const defaultGuardrails: GuardrailsConfig = {
  maxTurns: 24,
  loopWindow: 20,
  loopWarning: 3,
  loopLimit: 5,
  defaultTokenBudget: 250_000,
  reviewerProvider: 'openai',
  reviewerModel: null,
  autoResume: false,
  restartLimit: 3,
  steeringConsumption: 'one_at_a_time',
}

/**
 * 全局 API key / endpoint 设置面板。
 *
 * 4 个 provider key + Anthropic 自定义 base URL。明文展示，因为本地单用户场景安全
 * 收益小且会引入 keychain / safeStorage 复杂度（详见 spec / CLAUDE.md §5.4）。
 *
 * 优先级（adapter 侧）：agent.apiKey > app_settings > process.env。
 */
export function SettingsDialog({
  open,
  onOpenChange,
  initialTab = 'keys',
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  initialTab?: 'keys' | 'providers'
}) {
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [hintsLoading, setHintsLoading] = useState(false)
  const [tokenBusy, setTokenBusy] = useState(false)
  const [restartRequired, setRestartRequired] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [connectionHints, setConnectionHints] = useState<ConnectionHint[]>([])
  const [copiedUrl, setCopiedUrl] = useState<string | null>(null)
  const [tab, setTab] = useState<string>(initialTab)
  const [form, setForm] = useState<SettingsForm>({
    anthropicApiKey: '',
    anthropicBaseUrl: '',
    openaiApiKey: '',
    deepseekApiKey: '',
    arkApiKey: '',
    companionMode: 'off',
    mobileDeviceToken: '',
    deploymentPublishEnabled: false,
    deploymentPublishDir: '',
    deploymentPublicBaseUrl: '',
    guardrailsConfig: defaultGuardrails,
    workflowAgentLimit: 3,
  })
  const [reveal, setReveal] = useState<Record<keyof SettingsForm, boolean>>({
    anthropicApiKey: false,
    anthropicBaseUrl: false,
    openaiApiKey: false,
    deepseekApiKey: false,
    arkApiKey: false,
    companionMode: true,
    mobileDeviceToken: false,
    deploymentPublishEnabled: true,
    deploymentPublishDir: true,
    deploymentPublicBaseUrl: true,
    guardrailsConfig: true,
    workflowAgentLimit: false,
  })

  useEffect(() => {
    if (!open) return
    let cancelled = false

    void Promise.resolve()
      .then(() => {
        if (!cancelled) {
          setRestartRequired(false)
          setLoading(true)
        }
        return fetchAppSettings()
      })
      .then((s) => {
        if (!cancelled) setForm(rowToForm(s))
      })
      .catch((err) => console.error('[SettingsDialog] load failed', err))
      .finally(() => {
        if (!cancelled) setLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [open])

  useEffect(() => {
    if (!open) return
    let cancelled = false

    void Promise.resolve()
      .then(() => {
        if (!cancelled) setHintsLoading(true)
        return fetchConnectionHints()
      })
      .then((hints) => {
        if (!cancelled) setConnectionHints(hints)
      })
      .catch((err) => console.error('[SettingsDialog] load connection hints failed', err))
      .finally(() => {
        if (!cancelled) setHintsLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [open])

  const handleSave = async () => {
    if (busy) return
    const compression = form.guardrailsConfig.compaction
    if (compression) {
      const { provider, model, thresholdPercent, maxTokens } = compression
      if (!Number.isInteger(thresholdPercent) || thresholdPercent < 40 || thresholdPercent > 95 ||
          !Number.isInteger(maxTokens) || maxTokens < 500 || maxTokens > 8000 ||
          (provider !== 'inherit' && provider !== 'local' && !model?.trim())) {
        setTab('compaction')
        setSaveError('请填写压缩模型，并检查触发阈值和摘要上限是否在允许范围内。')
        return
      }
    }
    setBusy(true)
    setSaveError('')
    try {
      // 空串归一 null，明确「清空」语义
      const patch: AppSettingsPatchBody = {
        anthropicApiKey: form.anthropicApiKey.trim() || null,
        anthropicBaseUrl: form.anthropicBaseUrl.trim() || null,
        openaiApiKey: form.openaiApiKey.trim() || null,
        deepseekApiKey: form.deepseekApiKey.trim() || null,
        arkApiKey: form.arkApiKey.trim() || null,
        companionMode: form.companionMode,
        mobileDeviceToken: form.mobileDeviceToken.trim() || null,
        deploymentPublishEnabled: form.deploymentPublishEnabled,
        deploymentPublishDir: form.deploymentPublishDir.trim() || null,
        deploymentPublicBaseUrl: form.deploymentPublicBaseUrl.trim() || null,
        guardrailsConfig: { ...form.guardrailsConfig, reviewerModel: form.guardrailsConfig.reviewerModel?.trim() || null },
        workflowAgentLimit: form.workflowAgentLimit,
      }
      await updateAppSettings(patch)
      onOpenChange(false)
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const handleCopyHint = async (hint: ConnectionHint) => {
    try {
      await navigator.clipboard.writeText(hint.url)
      setCopiedUrl(hint.url)
      window.setTimeout(() => setCopiedUrl(null), 1200)
    } catch (err) {
      console.error('[SettingsDialog] copy connection hint failed', err)
    }
  }

  const handleCopyText = async (value: string) => {
    try {
      await navigator.clipboard.writeText(value)
      setCopiedUrl(value)
      window.setTimeout(() => setCopiedUrl(null), 1200)
    } catch (err) {
      console.error('[SettingsDialog] copy text failed', err)
    }
  }

  const handleEnableCompanion = async () => {
    if (busy) return
    setBusy(true)
    try {
      const next = await updateAppSettings({
        companionMode: 'tailnet',
        mobileDeviceToken: form.mobileDeviceToken.trim() || null,
      })
      setForm(rowToForm(next))
      setConnectionHints(await fetchConnectionHints())
      setRestartRequired(true)
    } catch (err) {
      console.error('[SettingsDialog] enable companion failed', err)
    } finally {
      setBusy(false)
    }
  }

  const handleDisableCompanion = async () => {
    if (busy) return
    setBusy(true)
    try {
      const next = await updateAppSettings({ companionMode: 'off' })
      setForm(rowToForm(next))
      setConnectionHints(await fetchConnectionHints())
      setRestartRequired(true)
    } catch (err) {
      console.error('[SettingsDialog] disable companion failed', err)
    } finally {
      setBusy(false)
    }
  }

  const handleRegenerateToken = async () => {
    if (tokenBusy) return
    setTokenBusy(true)
    try {
      const next = await regenerateMobileDeviceToken()
      setForm(rowToForm(next))
    } catch (err) {
      console.error('[SettingsDialog] regenerate mobile token failed', err)
    } finally {
      setTokenBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="grid max-h-[calc(100vh-2rem)] sm:max-w-2xl grid-rows-[auto_minmax(0,1fr)_auto] overflow-hidden">
        <DialogHeader>
          <DialogTitle>设置</DialogTitle>
          <DialogDescription className="sr-only">AgentHub 设置</DialogDescription>
        </DialogHeader>

        {loading ? (
          <div className="flex min-h-0 items-center justify-center">
            <Loader2 className="size-5 animate-spin text-muted-foreground" />
          </div>
        ) : (
          <Tabs value={tab} onValueChange={setTab} className="grid min-h-0 min-w-0 grid-rows-[auto_minmax(0,1fr)] gap-3">
            <div className="flex items-center justify-between gap-2">
              <TabsList className="min-w-0 justify-start overflow-x-auto">
                <TabsTrigger value="keys">
                  <KeyRound className="size-3.5" />
                  供应商 Key
                </TabsTrigger>
                <TabsTrigger value="mobile">
                  <Smartphone className="size-3.5" />
                  移动端
                </TabsTrigger>
                <TabsTrigger value="publish">
                  <FolderUp className="size-3.5" />
                  发布
                </TabsTrigger>
                <TabsTrigger value="compaction">上下文压缩</TabsTrigger>
                <TabsTrigger value="runtime">运行护栏</TabsTrigger>
                <TabsTrigger value="providers">本机 Agent</TabsTrigger>
              </TabsList>
              {tab === 'keys' && (
                <TooltipProvider>
                  <Tooltip>
                    <TooltipTrigger
                      type="button"
                      className="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition hover:bg-accent hover:text-foreground"
                      aria-label="供应商 Key 说明"
                    >
                      <Info className="size-4" />
                    </TooltipTrigger>
                    <TooltipContent side="bottom" align="end" className="max-w-72 whitespace-normal text-left leading-5">
                      填写常用供应商的 API Key。填写后将覆盖系统环境变量；留空则继续使用环境变量（如有）。
                      Agent 设置中单独配置的 Key 仍然优先级最高。
                    </TooltipContent>
                  </Tooltip>
                </TooltipProvider>
              )}
            </div>

            <div className="min-h-0 overflow-y-auto pr-1">
              <TabsContent value="keys" className="mt-0 flex flex-col gap-3 py-1">
                <KeyField
                  label="Anthropic API Key"
                  hint="用于 Claude Code adapter / custom anthropic provider。"
                  value={form.anthropicApiKey}
                  reveal={reveal.anthropicApiKey}
                  onChange={(v) => setForm((f) => ({ ...f, anthropicApiKey: v }))}
                  onToggleReveal={() =>
                    setReveal((r) => ({ ...r, anthropicApiKey: !r.anthropicApiKey }))
                  }
                />
                <KeyField
                  label="Anthropic Base URL（可选）"
                  hint="走第三方网关时填，如 https://anyrouter.top；留空走官方 endpoint。"
                  type="text"
                  value={form.anthropicBaseUrl}
                  reveal
                  onChange={(v) => setForm((f) => ({ ...f, anthropicBaseUrl: v }))}
                />
                <KeyField
                  label="OpenAI API Key"
                  value={form.openaiApiKey}
                  reveal={reveal.openaiApiKey}
                  onChange={(v) => setForm((f) => ({ ...f, openaiApiKey: v }))}
                  onToggleReveal={() => setReveal((r) => ({ ...r, openaiApiKey: !r.openaiApiKey }))}
                />
                <KeyField
                  label="DeepSeek API Key"
                  value={form.deepseekApiKey}
                  reveal={reveal.deepseekApiKey}
                  onChange={(v) => setForm((f) => ({ ...f, deepseekApiKey: v }))}
                  onToggleReveal={() => setReveal((r) => ({ ...r, deepseekApiKey: !r.deepseekApiKey }))}
                />
                <KeyField
                  label="Volcano Ark API Key"
                  value={form.arkApiKey}
                  reveal={reveal.arkApiKey}
                  onChange={(v) => setForm((f) => ({ ...f, arkApiKey: v }))}
                  onToggleReveal={() => setReveal((r) => ({ ...r, arkApiKey: !r.arkApiKey }))}
                />
              </TabsContent>

              <TabsContent value="mobile" className="mt-0 py-1">
                <MobileConnectionHints
                  hints={connectionHints}
                  loading={hintsLoading}
                  copiedUrl={copiedUrl}
                  companionMode={form.companionMode}
                  mobileDeviceToken={form.mobileDeviceToken}
                  busy={busy}
                  tokenBusy={tokenBusy}
                  restartRequired={restartRequired}
                  onCopy={(hint) => void handleCopyHint(hint)}
                  onCopyText={(value) => void handleCopyText(value)}
                  onEnable={() => void handleEnableCompanion()}
                  onDisable={() => void handleDisableCompanion()}
                  onRegenerateToken={() => void handleRegenerateToken()}
                />
              </TabsContent>

              <TabsContent value="publish" className="mt-0 py-1">
                <DeploymentPublishSettings
                  enabled={form.deploymentPublishEnabled}
                  publishDir={form.deploymentPublishDir}
                  publicBaseUrl={form.deploymentPublicBaseUrl}
                  onEnabledChange={(deploymentPublishEnabled) =>
                    setForm((f) => ({ ...f, deploymentPublishEnabled }))
                  }
                  onPublishDirChange={(deploymentPublishDir) =>
                    setForm((f) => ({ ...f, deploymentPublishDir }))
                  }
                  onPublicBaseUrlChange={(deploymentPublicBaseUrl) =>
                    setForm((f) => ({ ...f, deploymentPublicBaseUrl }))
                  }
                />
              </TabsContent>
              <TabsContent value="providers" className="mt-0 py-1"><WorkflowProviderSettings /></TabsContent>
              <TabsContent value="compaction" className="mt-0 py-1">
                <CompactionSettings value={form.guardrailsConfig.compaction ?? defaultCompaction}
                  onChange={(compaction) => {
                    setSaveError('')
                    setForm((f) => ({ ...f, guardrailsConfig: { ...f.guardrailsConfig, compaction } }))
                  }} />
              </TabsContent>
              <TabsContent value="runtime" className="mt-0 py-1">
                <label className="mb-4 flex items-center justify-between gap-3 text-sm">
                  工作流 Agent 并发数
                  <input type="number" min={1} max={16} value={form.workflowAgentLimit} className="w-20 rounded border px-2 py-1"
                    onChange={(e) => {
                      const workflowAgentLimit = e.target.valueAsNumber
                      if (Number.isInteger(workflowAgentLimit) && workflowAgentLimit >= 1 && workflowAgentLimit <= 16) {
                        setForm((current) => ({ ...current, workflowAgentLimit }))
                      }
                    }} />
                </label>
                <GuardrailsSettings value={form.guardrailsConfig} onChange={(guardrailsConfig) => setForm((f) => ({ ...f, guardrailsConfig }))} />
              </TabsContent>
            </div>
          </Tabs>
        )}

        {saveError && <p role="alert" className="break-words text-xs text-destructive">{saveError}</p>}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={busy}>
            取消
          </Button>
          <Button onClick={() => void handleSave()} disabled={busy || loading}>
            {busy ? '保存中…' : '保存'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function CompactionSettings({ value, onChange }: {
  value: CompactionConfig
  onChange: (next: CompactionConfig) => void
}) {
  const agents = useAppStore((s) => s.agents)
  const { provider } = value
  const remote = provider !== 'inherit' && provider !== 'local'
  const defaults = {
    deepseek: 'deepseek-chat', openai: 'gpt-4o-mini',
    anthropic: AGENT_BUILDER_PROVIDER_DEFAULTS.anthropic.defaultModel,
    'volcano-ark': AGENT_BUILDER_PROVIDER_DEFAULTS['volcano-ark'].defaultModel,
  }
  const models = new Set<string>()
  if (remote) {
    models.add(defaults[provider])
    for (const agent of Object.values(agents)) {
      if (agent.adapterName === 'custom' && agent.modelProvider === provider && agent.modelId) {
        models.add(agent.modelId)
      }
    }
  }
  return (
    <div className="grid gap-4 text-sm">
      <p className="text-xs leading-5 text-muted-foreground">
        同一聊天中的 Agent 共用一份摘要。最近对话和置顶消息保留原文，旧消息仍可搜索。
      </p>
      <div className="grid gap-3 sm:grid-cols-2">
        <SettingsChoice<CompactionConfig['provider']> label="压缩方式" value={provider}
          choices={{ inherit: '沿用环境配置', local: '仅本地摘录', deepseek: 'DeepSeek',
            openai: 'OpenAI', anthropic: 'Anthropic', 'volcano-ark': '火山方舟' }}
          onChange={(next) => onChange({ ...value, provider: next,
            model: next === 'local' || next === 'inherit' ? null : defaults[next] })} />
        {remote && (
          <div className="grid min-w-0 gap-1">
            <label htmlFor="compaction-model">压缩模型</label>
            <div className="flex min-w-0 gap-1">
              <Input id="compaction-model" placeholder="选择或输入模型 ID" maxLength={200}
                value={value.model ?? ''} onChange={(e) => onChange({ ...value, model: e.target.value })} />
              <DropdownMenu>
                <DropdownMenuTrigger render={<Button type="button" variant="outline" size="icon" aria-label="选择已有模型" />}>
                  <ChevronDown className="size-4" />
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="w-64">
                  <DropdownMenuRadioGroup value={value.model ?? ''} onValueChange={(model) => onChange({ ...value, model })}>
                    {[...models].map((model) => (
                      <DropdownMenuRadioItem key={model} value={model} closeOnClick>
                        <span className="break-all">{model}</span>
                      </DropdownMenuRadioItem>
                    ))}
                  </DropdownMenuRadioGroup>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          </div>
        )}
      </div>
      <p className="text-xs leading-5 text-muted-foreground">
        {remote ? '自动压缩和 /compact 都会把脱敏后的早期对话和上次摘要发给所选模型，可能产生费用。请在「供应商 Key」或环境变量中配置全局密钥。'
          : provider === 'local' ? '使用规则提取原文，不调用额外模型。'
          : '未设置环境变量时，自动压缩用本地摘录，手动压缩优先使用已配置的 DeepSeek 或 OpenAI。'}
      </p>
      <div className="grid grid-cols-2 gap-3">
        <label className="grid gap-1">
          触发阈值（%）
          <Input type="number" min={40} max={95} value={value.thresholdPercent || ''}
            onChange={(e) => onChange({ ...value, thresholdPercent: Number(e.target.value) })} />
          <span className="text-xs text-muted-foreground">历史预算的 40% 至 95%</span>
        </label>
        <label className="grid gap-1">
          摘要上限（tokens）
          <Input type="number" min={500} max={8000} value={value.maxTokens || ''}
            onChange={(e) => onChange({ ...value, maxTokens: Number(e.target.value) })} />
          <span className="text-xs text-muted-foreground">估算值，500 至 8000</span>
        </label>
      </div>
      {provider !== 'local' && (
        <div className="grid gap-1.5">
          <label className="flex items-center gap-2">
            <Checkbox checked={value.fallbackLocal} onCheckedChange={(fallbackLocal) => onChange({ ...value, fallbackLocal })} />
            模型压缩失败时使用本地摘录
          </label>
          <p className="pl-6 text-xs text-muted-foreground">关闭后，模型不可用时跳过压缩，保留原上下文。</p>
        </div>
      )}
      <button type="button" className="justify-self-start text-xs text-muted-foreground hover:underline"
        onClick={() => onChange(defaultCompaction)}>恢复压缩默认设置</button>
    </div>
  )
}

function SettingsChoice<Value extends string>({ label, value, choices, onChange }: {
  label: string
  value: Value
  choices: Record<Value, string>
  onChange: (value: Value) => void
}) {
  return (
    <div className="grid gap-1">
      <span>{label}</span>
      <DropdownMenu>
        <DropdownMenuTrigger render={<Button type="button" variant="outline" aria-label={label} className="justify-between" />}>
          {choices[value]}
          <ChevronDown className="size-3 text-muted-foreground" />
        </DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuRadioGroup value={value} onValueChange={(next) => onChange(next as Value)}>
            {(Object.keys(choices) as Value[]).map((choice) => (
              <DropdownMenuRadioItem key={choice} value={choice} closeOnClick>{choices[choice]}</DropdownMenuRadioItem>
            ))}
          </DropdownMenuRadioGroup>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  )
}

function GuardrailsSettings({ value, onChange }: { value: GuardrailsConfig; onChange: (value: GuardrailsConfig) => void }) {
  const numbers = [
    { key: 'maxTurns', label: '最大模型轮数', min: 2, max: 100 },
    { key: 'loopWindow', label: '循环检测窗口', min: 2, max: 200 },
    { key: 'loopWarning', label: '循环提醒次数', min: 1, max: 199 },
    { key: 'loopLimit', label: '循环熔断次数', min: 2, max: 200 },
    { key: 'restartLimit', label: '连续恢复次数上限', min: 1, max: 20 },
  ] as const
  return (
    <div className="grid gap-3 text-sm">
      <div className="grid grid-cols-2 gap-3">
        {numbers.map(({ key, label, min, max }) => (
          <label key={key} className="grid gap-1">
            {label}
            <Input type="number" min={min} max={max} value={value[key]} onChange={(event) => onChange({ ...value, [key]: Number(event.target.value) })} />
          </label>
        ))}
        <label className="grid gap-1">
          默认 Token 预算
          <Input type="number" min={1} placeholder="留空关闭预算" value={value.defaultTokenBudget ?? ''}
            onChange={(event) => onChange({ ...value, defaultTokenBudget: event.target.value ? Number(event.target.value) : null })} />
        </label>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <SettingsChoice label="Auto 评审供应商" value={value.reviewerProvider}
          choices={{ openai: 'OpenAI', anthropic: 'Anthropic', deepseek: 'DeepSeek', 'volcano-ark': '火山方舟' }}
          onChange={(reviewerProvider) => onChange({ ...value, reviewerProvider })} />
        <label className="grid gap-1">
          Auto 评审模型
          <Input placeholder="留空转人工" maxLength={200} value={value.reviewerModel ?? ''}
            onChange={(event) => onChange({ ...value, reviewerModel: event.target.value || null })} />
        </label>
      </div>
      <label className="flex items-center gap-2">
        <Checkbox checked={value.autoResume} onCheckedChange={(autoResume) => onChange({ ...value, autoResume })} />
        自动继续崩溃中断的运行
      </label>
      <SettingsChoice label="插话消费方式" value={value.steeringConsumption}
        choices={{ one_at_a_time: '逐条送达', all: '合并送达' }}
        onChange={(steeringConsumption) => onChange({ ...value, steeringConsumption })} />
    </div>
  )
}

function MobileConnectionHints({
  hints,
  loading,
  copiedUrl,
  companionMode,
  mobileDeviceToken,
  busy,
  tokenBusy,
  restartRequired,
  onCopy,
  onCopyText,
  onEnable,
  onDisable,
  onRegenerateToken,
}: {
  hints: ConnectionHint[]
  loading: boolean
  copiedUrl: string | null
  companionMode: 'off' | 'lan' | 'tailnet'
  mobileDeviceToken: string
  busy: boolean
  tokenBusy: boolean
  restartRequired: boolean
  onCopy: (hint: ConnectionHint) => void
  onCopyText: (value: string) => void
  onEnable: () => void
  onDisable: () => void
  onRegenerateToken: () => void
}) {
  const enabled = companionMode !== 'off'

  return (
    <section className="rounded-lg border bg-muted/30 p-3">
      <div className="mb-3 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Smartphone className="size-4 text-muted-foreground" />
          <h3 className="text-sm font-medium">移动端连接</h3>
        </div>
        <Button
          type="button"
          size="sm"
          variant={enabled ? 'outline' : 'default'}
          disabled={busy}
          onClick={enabled ? onDisable : onEnable}
        >
          <Power className="size-3.5" />
          {enabled ? '关闭' : '开启'}
        </Button>
      </div>

      {loading ? (
        <div className="flex h-16 items-center justify-center">
          <Loader2 className="size-4 animate-spin text-muted-foreground" />
        </div>
      ) : (
        <div className="flex flex-col gap-2">
          {restartRequired && (
            <div className="flex gap-2 rounded-md border border-amber-200 bg-amber-50 px-2 py-2 text-amber-900 dark:border-amber-900/70 dark:bg-amber-950/40 dark:text-amber-200">
              <AlertTriangle className="mt-0.5 size-4 flex-none" />
              <div className="min-w-0">
                <p className="text-xs font-semibold">请重启桌面端 App</p>
                <p className="mt-1 text-[11px] leading-4">
                  开启或关闭移动端连接后，监听地址需要重启后才会生效。
                </p>
              </div>
            </div>
          )}

          <div className="rounded-md border bg-background px-2 py-2">
            <div className="flex items-center justify-between gap-2">
              <div className="flex min-w-0 items-center gap-2">
                <KeyRound className="size-4 flex-none text-muted-foreground" />
                <div className="min-w-0">
                  <p className="text-xs font-medium">{enabled ? '已开启' : '未开启'}</p>
                  <p className="truncate text-[11px] text-muted-foreground">
                    {enabled ? '重启桌面端后生效' : '开启后生成设备 token'}
                  </p>
                </div>
              </div>
              {mobileDeviceToken && (
                <Button
                  type="button"
                  size="icon-sm"
                  variant="ghost"
                  aria-label="复制设备 token"
                  title="复制 token"
                  onClick={() => onCopyText(mobileDeviceToken)}
                >
                  {copiedUrl === mobileDeviceToken ? (
                    <Check className="size-4" />
                  ) : (
                    <Clipboard className="size-4" />
                  )}
                </Button>
              )}
            </div>
            {mobileDeviceToken && (
              <p className="mt-2 truncate font-mono text-[11px] text-muted-foreground">
                {mobileDeviceToken}
              </p>
            )}
          </div>

          {enabled && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={tokenBusy}
              onClick={onRegenerateToken}
            >
              {tokenBusy ? <Loader2 className="size-3.5 animate-spin" /> : <RotateCw className="size-3.5" />}
              重新生成 token
            </Button>
          )}

          {hints.map((hint) => (
            <div
              key={hint.url}
              className="flex items-center gap-2 rounded-md border bg-background px-2 py-2"
            >
              {hintIcon(hint.kind)}
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="text-xs font-medium">{hint.label}</span>
                  {hint.interfaceName && (
                    <span className="text-[10px] text-muted-foreground">{hint.interfaceName}</span>
                  )}
                </div>
                <p className="truncate font-mono text-[11px] text-muted-foreground">{hint.url}</p>
              </div>
              <Button
                type="button"
                size="icon-sm"
                variant="ghost"
                aria-label={`复制 ${hint.label} 地址`}
                title="复制"
                onClick={() => onCopy(hint)}
              >
                {copiedUrl === hint.url ? <Check className="size-4" /> : <Clipboard className="size-4" />}
              </Button>
            </div>
          ))}
        </div>
      )}
    </section>
  )
}

function DeploymentPublishSettings({
  enabled,
  publishDir,
  publicBaseUrl,
  onEnabledChange,
  onPublishDirChange,
  onPublicBaseUrlChange,
}: {
  enabled: boolean
  publishDir: string
  publicBaseUrl: string
  onEnabledChange: (enabled: boolean) => void
  onPublishDirChange: (value: string) => void
  onPublicBaseUrlChange: (value: string) => void
}) {
  return (
    <section className="rounded-lg border bg-muted/30 p-3">
      <div className="mb-3 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <FolderUp className="size-4 text-muted-foreground" />
          <h3 className="text-sm font-medium">外部静态发布</h3>
        </div>
        <label className="inline-flex items-center gap-2 text-xs text-muted-foreground">
          <Checkbox checked={enabled} onCheckedChange={onEnabledChange} />
          启用
        </label>
      </div>

      <div className="grid gap-3">
        <div className="grid gap-1.5">
          <label className="text-xs font-medium">发布目录</label>
          <Input
            value={publishDir}
            onChange={(event) => onPublishDirChange(event.target.value)}
            placeholder="D:\\sites\\agenthub"
          />
          <p className="text-[11px] leading-4 text-muted-foreground">
            AgentHub 会写入该目录下的 dep_xxx 子目录。
          </p>
        </div>
        <div className="grid gap-1.5">
          <label className="text-xs font-medium">公开根 URL</label>
          <Input
            value={publicBaseUrl}
            onChange={(event) => onPublicBaseUrlChange(event.target.value)}
            placeholder="https://example.com/apps"
          />
          <p className="text-[11px] leading-4 text-muted-foreground">
            部署卡片会返回公开根 URL 加 deployment id 的地址。
          </p>
        </div>
      </div>
    </section>
  )
}

function hintIcon(kind: ConnectionHint['kind']) {
  switch (kind) {
    case 'tailscale':
    case 'lan':
      return <Network className="size-4 flex-none text-muted-foreground" />
    case 'local':
      return <Monitor className="size-4 flex-none text-muted-foreground" />
  }
}

function KeyField({
  label,
  hint,
  value,
  reveal,
  type = 'password',
  onChange,
  onToggleReveal,
}: {
  label: string
  hint?: string
  value: string
  reveal: boolean
  type?: 'password' | 'text'
  onChange: (v: string) => void
  onToggleReveal?: () => void
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <label className="text-xs font-medium">{label}</label>
      <div className="relative">
        <Input
          type={type === 'text' || reveal ? 'text' : 'password'}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          autoComplete="off"
          spellCheck={false}
          className={onToggleReveal ? 'pr-9 font-mono text-xs' : 'font-mono text-xs'}
        />
        {onToggleReveal && (
          <button
            type="button"
            onClick={onToggleReveal}
            className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
            title={reveal ? '隐藏' : '显示'}
          >
            {reveal ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
          </button>
        )}
      </div>
      {hint && <p className="text-[10px] text-muted-foreground/80">{hint}</p>}
    </div>
  )
}

/** 设置 button 入口，挂在 Sidebar header。 */
export function SettingsButton() {
  const [open, setOpen] = useState(false)

  useEffect(() => {
    return subscribeUiCommand((command) => {
      if (command === 'open-settings') setOpen(true)
    })
  }, [])

  return (
    <>
      <Button
        size="icon"
        variant="ghost"
        className="group"
        onClick={() => setOpen(true)}
        title="API 设置"
        aria-label="API 设置"
      >
        <SettingsIcon className="size-4 motion-safe:transition-transform motion-safe:duration-300 motion-safe:ease-out motion-safe:group-hover:rotate-45 motion-safe:group-active:scale-90" />
      </Button>
      <SettingsDialog open={open} onOpenChange={setOpen} />
    </>
  )
}

function rowToForm(row: AppSettingsRow): SettingsForm {
  return {
    anthropicApiKey: row.anthropicApiKey ?? '',
    anthropicBaseUrl: row.anthropicBaseUrl ?? '',
    openaiApiKey: row.openaiApiKey ?? '',
    deepseekApiKey: row.deepseekApiKey ?? '',
    arkApiKey: row.arkApiKey ?? '',
    companionMode: row.companionMode,
    mobileDeviceToken: row.mobileDeviceToken ?? '',
    deploymentPublishEnabled: row.deploymentPublishEnabled,
    deploymentPublishDir: row.deploymentPublishDir ?? '',
    deploymentPublicBaseUrl: row.deploymentPublicBaseUrl ?? '',
    guardrailsConfig: row.guardrailsConfig ?? defaultGuardrails,
    workflowAgentLimit: row.workflowAgentLimit ?? 3,
  }
}
