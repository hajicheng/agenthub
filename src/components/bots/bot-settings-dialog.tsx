'use client'

import { AlertTriangle, Archive, ArchiveRestore, ArrowDown, ArrowUp, Plus, RefreshCw, Trash2 } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'
import type { BotRecord } from '@/db/schema'
import {
  BotConflictError,
  fetchBot,
  fetchBotFile,
  fetchBots,
  fetchConversations,
  updateBot,
  updateBotFile,
  updateBotMemoryGrant,
} from '@/lib/api'
import { fetchWorkflowProviders } from '@/lib/ws/workflow-ws-service'
import { useAgentList, useAppStore } from '@/stores/app-store'

import { AvatarPicker } from './bot-avatar'
import { BotAgentPicker, botTargets, resolveBotAgentId, type BotChoice, type Directory } from './bot-agent-picker'

export const REVIEW_SOUL_TEMPLATE = [
  '你负责代码审查。优先发现会导致数据丢失、错误结果或行为回退的问题。',
  '先列出具体问题，再给出验证建议。每条问题写明文件、行号、触发条件和影响。',
  '缺少证据时标记待验证。没有发现问题时说明已检查的范围。',
  '仅在用户明确要求时修改文件。',
].join('\n')

type SettingsTab = 'profile' | 'soul' | 'memory' | 'runtime'

function parseEntries(content: string): string[] {
  return content
    .replace(/\r\n/g, '\n')
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => (line.startsWith('- ') ? line.slice(2).trim() : line))
    .filter(Boolean)
}

function serializeEntries(entries: string[]): string {
  const cleaned = entries.map((e) => e.trim()).filter(Boolean)
  if (!cleaned.length) return ''
  return cleaned.map((line) => (line.startsWith('- ') ? line : `- ${line}`)).join('\n') + '\n'
}

export function BotSettingsDialog({
  botId,
  initialTab = 'profile',
  onOpenChange,
}: {
  botId: string
  initialTab?: SettingsTab
  onOpenChange: (open: boolean) => void
}) {
  const agents = useAgentList()
  const [tab, setTab] = useState<SettingsTab>(initialTab)
  const [bot, setBot] = useState<BotRecord | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState('')
  const [statusMessage, setStatusMessage] = useState('')

  // Profile tab draft
  const [name, setName] = useState('')
  const [avatar, setAvatar] = useState('penguin')

  // Soul tab draft
  const [soulDraft, setSoulDraft] = useState('')
  const [soulRevision, setSoulRevision] = useState(1)
  const [soulConflict, setSoulConflict] = useState<{ revision: number; content?: string } | null>(null)

  // Memory tab draft
  const [memoryEntries, setMemoryEntries] = useState<string[]>([])
  const [newEntry, setNewEntry] = useState('')
  const [memoryRevision, setMemoryRevision] = useState(1)
  const [memoryConflict, setMemoryConflict] = useState<{ revision: number; content?: string } | null>(null)
  const [confirmClear, setConfirmClear] = useState(false)

  // Runtime tab draft
  const [directory, setDirectory] = useState<Directory>()
  const [choice, setChoice] = useState<BotChoice>()

  const syncStore = useCallback(async (updatedBot?: BotRecord) => {
    const store = useAppStore.getState()
    if (updatedBot) store.upsertBot(updatedBot)
    try {
      const [allBots, allConvs] = await Promise.all([fetchBots(), fetchConversations()])
      store.setBots(allBots)
      store.setConversations(allConvs)
    } catch {
      // Keep local update if refresh fails transiently
    }
  }, [])

  const loadAll = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [detail, soul, memory] = await Promise.all([
        fetchBot(botId),
        fetchBotFile(botId, 'soul'),
        fetchBotFile(botId, 'memory'),
      ])
      setBot(detail)
      setName(detail.name)
      setAvatar(detail.avatar)
      setSoulDraft(soul.content)
      setSoulRevision(soul.revision)
      setSoulConflict(null)
      setMemoryEntries(parseEntries(memory.content))
      setMemoryRevision(memory.revision)
      setMemoryConflict(null)
      if (detail.agentId) {
        setChoice({
          id: detail.agentId,
          modelId: detail.modelId ?? undefined,
          reasoningEffort: detail.reasoningEffort ?? undefined,
        })
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setLoading(false)
    }
  }, [botId])

  useEffect(() => {
    void loadAll()
    void fetchWorkflowProviders().then(setDirectory).catch(() => {})
  }, [loadAll])

  const targets = botTargets(agents, directory)
  const selectedTarget = targets.find((t) => t.id === choice?.id)

  async function saveProfile() {
    if (!bot || busy) return
    setBusy(true)
    setError('')
    setStatusMessage('')
    try {
      const updated = await updateBot(bot.id, {
        expectedRevision: bot.revision,
        name: name.trim(),
        avatar,
      })
      setBot(updated)
      setSoulRevision(updated.revision)
      setMemoryRevision(updated.revision)
      await syncStore(updated)
      setStatusMessage('基本资料已保存')
    } catch (cause) {
      if (cause instanceof BotConflictError) {
        setError(`版本冲突（当前版本 v${cause.currentRevision}），请刷新后重试`)
      } else {
        setError(cause instanceof Error ? cause.message : String(cause))
      }
    } finally {
      setBusy(false)
    }
  }

  async function toggleArchive() {
    if (!bot || busy) return
    setBusy(true)
    setError('')
    setStatusMessage('')
    try {
      const nextState = bot.state === 'archived' ? 'active' : 'archived'
      const updated = await updateBot(bot.id, {
        expectedRevision: bot.revision,
        state: nextState,
      })
      setBot(updated)
      setSoulRevision(updated.revision)
      setMemoryRevision(updated.revision)
      setStatusMessage(nextState === 'archived' ? '已归档此 Bot' : '已恢复此 Bot')
      await syncStore(updated)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }

  async function saveSoul() {
    if (!bot || busy) return
    setBusy(true)
    setError('')
    setStatusMessage('')
    try {
      const res = await updateBotFile(bot.id, 'soul', {
        expectedRevision: soulRevision,
        content: soulDraft,
      })
      setSoulDraft(res.content)
      setSoulRevision(res.revision)
      setMemoryRevision(res.revision)
      setSoulConflict(null)
      const fresh = await fetchBot(bot.id)
      setBot(fresh)
      await syncStore(fresh)
      setStatusMessage('身份与工作方式已保存，将在后续新运行中生效')
    } catch (cause) {
      if (cause instanceof BotConflictError) {
        // Keep local draft intact so user can reload or merge
        setSoulConflict({ revision: cause.currentRevision, content: cause.currentContent })
        setError(`版本冲突：检测到最新版本 v${cause.currentRevision}，已保留你的草稿`)
      } else {
        setError(cause instanceof Error ? cause.message : String(cause))
      }
    } finally {
      setBusy(false)
    }
  }

  async function saveMemory(entriesToSave: string[] = memoryEntries, clearSuccessText?: string) {
    if (!bot || busy) return
    setBusy(true)
    setError('')
    setStatusMessage('')
    try {
      const serialized = serializeEntries(entriesToSave)
      const res = await updateBotFile(bot.id, 'memory', {
        expectedRevision: memoryRevision,
        content: serialized,
      })
      setMemoryEntries(parseEntries(res.content))
      setMemoryRevision(res.revision)
      setSoulRevision(res.revision)
      setMemoryConflict(null)
      setConfirmClear(false)
      const fresh = await fetchBot(bot.id)
      setBot(fresh)
      await syncStore(fresh)
      setStatusMessage(clearSuccessText ?? '长期记忆已保存')
    } catch (cause) {
      if (cause instanceof BotConflictError) {
        setMemoryConflict({ revision: cause.currentRevision, content: cause.currentContent })
        setError(`版本冲突：检测到最新版本 v${cause.currentRevision}，已保留你的本地草稿`)
      } else {
        setError(cause instanceof Error ? cause.message : String(cause))
      }
    } finally {
      setBusy(false)
    }
  }

  async function toggleMemoryEnabled(next: boolean) {
    if (!bot || busy) return
    setBusy(true)
    setError('')
    setStatusMessage('')
    try {
      const updated = await updateBot(bot.id, {
        expectedRevision: bot.revision,
        memoryEnabled: next,
      })
      setBot(updated)
      setSoulRevision(updated.revision)
      setMemoryRevision(updated.revision)
      setStatusMessage(next ? '已启用长期记忆读取' : '已全局禁用此 Bot 的长期记忆读取（优先于所有群聊与编排授权）')
      await syncStore(updated)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }

  async function revokeGrant(scopeKind: 'group_chat' | 'workflow_node', scopeId: string, nodeId: string) {
    if (!bot || busy) return
    setBusy(true)
    setError('')
    try {
      await updateBotMemoryGrant(bot.id, { scopeKind, scopeId, nodeId, allowed: false })
      const fresh = await fetchBot(bot.id)
      setBot(fresh)
      setStatusMessage('已撤销该入口的长期记忆读取授权')
      await syncStore(fresh)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }

  async function saveRuntime() {
    if (!bot || busy || bot.sourceKind === 'workflow') return
    setBusy(true)
    setError('')
    setStatusMessage('')
    try {
      if (!selectedTarget) throw new Error('请重新选择智能体')
      const agentId = await resolveBotAgentId(selectedTarget)
      const updated = await updateBot(bot.id, {
        expectedRevision: bot.revision,
        agentId,
        modelId: choice?.modelId ?? null,
        reasoningEffort: choice?.reasoningEffort ?? null,
      })
      setBot(updated)
      setSoulRevision(updated.revision)
      setMemoryRevision(updated.revision)
      setChoice({ id: agentId, modelId: updated.modelId ?? undefined, reasoningEffort: updated.reasoningEffort ?? undefined })
      await syncStore(updated)
      setStatusMessage('默认执行配置已保存')
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }

  const groupImpacts = bot?.impacts?.groups ?? []
  const workflowImpacts = bot?.impacts?.workflows ?? []

  return (
    <Dialog open onOpenChange={(open) => { if (!busy) onOpenChange(open) }}>
      <DialogContent className="max-h-[90dvh] gap-0 overflow-y-auto rounded-2xl p-0 sm:max-w-[580px]">
        <div className="border-b px-6 pt-5 pb-3">
          <div className="flex items-center justify-between gap-2">
            <div>
              <DialogTitle className="text-base font-semibold">
                Bot 设置{bot ? ` · ${bot.name}` : ''}
              </DialogTitle>
              <DialogDescription className="text-xs text-muted-foreground">
                管理独立身份、工作方式、长期记忆与默认执行配置（版本 v{bot?.revision ?? 1}）
              </DialogDescription>
            </div>
          </div>

          <div className="mt-3 flex gap-1 rounded-lg bg-muted/60 p-1" role="tablist" aria-label="Bot 设置分区">
            {([
              ['profile', '基本资料'],
              ['soul', '身份与工作方式'],
              ['memory', '长期记忆'],
              ['runtime', '执行配置'],
            ] as const).map(([key, label]) => (
              <button
                key={key}
                type="button"
                role="tab"
                aria-selected={tab === key}
                onClick={() => { setTab(key); setError(''); setStatusMessage('') }}
                className="flex-1 rounded-md px-2 py-1.5 text-xs font-medium text-muted-foreground transition aria-selected:bg-background aria-selected:text-foreground aria-selected:shadow-xs"
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        <div className="space-y-4 px-6 py-4">
          {loading ? (
            <p className="py-8 text-center text-xs text-muted-foreground">正在加载 Bot 配置…</p>
          ) : !bot ? (
            <p role="alert" className="py-4 text-xs text-destructive">{error || '无法加载 Bot'}</p>
          ) : (
            <>
              {(groupImpacts.length > 0 || workflowImpacts.length > 0) && (
                <div className="rounded-xl border border-border/70 bg-muted/30 px-3.5 py-2.5 text-xs text-muted-foreground">
                  <span className="font-medium text-foreground">本次修改将影响：</span>
                  {groupImpacts.length > 0 && (
                    <span> 群聊（{groupImpacts.map((g) => g.name).join('、')}）</span>
                  )}
                  {groupImpacts.length > 0 && workflowImpacts.length > 0 && <span>、</span>}
                  {workflowImpacts.length > 0 && (
                    <span> 编排（{workflowImpacts.map((w) => w.name).join('、')}）</span>
                  )}
                  <span>。运行中的任务保持原版本，后续新运行将使用新配置。</span>
                </div>
              )}

              {tab === 'profile' && (
                <div className="space-y-4">
                  <div className="flex items-center gap-4">
                    <AvatarPicker value={avatar} onChange={setAvatar} onError={setError} onBusy={setUploading} />
                    <div className="min-w-0 flex-1 space-y-1.5">
                      <label className="text-xs font-medium text-muted-foreground" htmlFor="bot-settings-name">Bot 名称</label>
                      <input
                        id="bot-settings-name"
                        aria-label="Bot 名称"
                        value={name}
                        maxLength={100}
                        onChange={(e) => setName(e.target.value)}
                        className="w-full rounded-lg border bg-background px-3 py-2 text-sm font-medium outline-none focus:border-ring focus:ring-2 focus:ring-ring/20"
                      />
                      <p className="text-[11px] text-muted-foreground">
                        Bot 名称独立于各聊天标题。改名时会自动检查所在群聊的 @ 点名冲突，历史消息保留原署名。
                      </p>
                    </div>
                  </div>

                  <div className="flex items-center justify-between gap-2 border-t pt-4">
                    <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => void toggleArchive()}>
                      {bot.state === 'archived' ? (
                        <><ArchiveRestore className="mr-1.5 size-3.5" />恢复此 Bot</>
                      ) : (
                        <><Archive className="mr-1.5 size-3.5" />归档此 Bot</>
                      )}
                    </Button>
                    <Button type="button" size="sm" disabled={busy || uploading || !name.trim()} onClick={() => void saveProfile()}>
                      {busy ? '保存中…' : '保存基本资料'}
                    </Button>
                  </div>
                </div>
              )}

              {tab === 'soul' && (
                <div className="space-y-3">
                  <div className="flex items-center justify-between gap-2">
                    <label htmlFor="bot-soul-editor" className="text-xs font-medium text-muted-foreground">
                      职责与工作方式（SOUL.md · {soulDraft.length} / 4000 字符）
                    </label>
                    <button
                      type="button"
                      className="text-xs text-primary hover:underline"
                      onClick={() => setSoulDraft(REVIEW_SOUL_TEMPLATE)}
                    >
                      填入代码审查模板
                    </button>
                  </div>
                  <textarea
                    id="bot-soul-editor"
                    aria-label="身份与工作方式正文"
                    rows={8}
                    maxLength={4000}
                    value={soulDraft}
                    onChange={(e) => setSoulDraft(e.target.value)}
                    placeholder="描述这个 Bot 的职责、输出格式与工作习惯。注意：只读等硬性权限仍由工具和审批层控制。"
                    className="block w-full resize-y rounded-xl border bg-background px-3.5 py-2.5 text-sm leading-relaxed outline-none focus:border-ring focus:ring-2 focus:ring-ring/20"
                  />
                  <p className="text-[11px] text-muted-foreground">
                    文字描述用于规范行为方式，不能替代或绕过工具权限、目录边界与人工审批。
                  </p>
                  {soulConflict && (
                    <div role="alert" className="space-y-2 rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 text-xs">
                      <p className="font-medium text-amber-700 dark:text-amber-300">
                        检测到版本冲突（服务器最新为 v{soulConflict.revision}），你的本地草稿已保留。
                      </p>
                      {soulConflict.content !== undefined && (
                        <pre className="max-h-28 overflow-auto whitespace-pre-wrap rounded bg-background/80 p-2 text-[11px]">
                          {soulConflict.content || '（空）'}
                        </pre>
                      )}
                      <div className="flex gap-2">
                        <Button
                          type="button"
                          size="xs"
                          variant="outline"
                          onClick={() => {
                            if (soulConflict.content !== undefined) setSoulDraft(soulConflict.content)
                            setSoulRevision(soulConflict.revision)
                            setSoulConflict(null)
                            setError('')
                          }}
                        >
                          <RefreshCw className="mr-1 size-3" />采用最新版本
                        </Button>
                        <Button
                          type="button"
                          size="xs"
                          variant="secondary"
                          onClick={() => {
                            setSoulRevision(soulConflict.revision)
                            setSoulConflict(null)
                            setError('')
                          }}
                        >
                          保留当前草稿并基于 v{soulConflict.revision} 重试
                        </Button>
                      </div>
                    </div>
                  )}
                  <div className="flex justify-end">
                    <Button type="button" size="sm" disabled={busy} onClick={() => void saveSoul()}>
                      {busy ? '保存中…' : '保存身份与工作方式'}
                    </Button>
                  </div>
                </div>
              )}

              {tab === 'memory' && (
                <div className="space-y-3">
                  <label className="flex cursor-pointer items-center justify-between rounded-xl border bg-muted/20 px-3.5 py-2.5 text-xs">
                    <div>
                      <div className="font-medium text-foreground">允许此 Bot 读取长期记忆</div>
                      <div className="text-[11px] text-muted-foreground">
                        关闭后，主聊天、附加聊天、群聊和编排节点均不会读取其长期记忆。
                      </div>
                    </div>
                    <input
                      type="checkbox"
                      aria-label="允许读取长期记忆"
                      checked={bot.memoryEnabled}
                      disabled={busy}
                      onChange={(e) => void toggleMemoryEnabled(e.target.checked)}
                      className="size-4 accent-primary"
                    />
                  </label>

                  <div className="flex gap-2">
                    <input
                      aria-label="新增长期记忆条目"
                      placeholder="输入要长期记住的偏好或事实（例如：用户希望用简体中文交流）"
                      value={newEntry}
                      onChange={(e) => setNewEntry(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' && newEntry.trim()) {
                          e.preventDefault()
                          setMemoryEntries((prev) => [...prev, newEntry.trim()])
                          setNewEntry('')
                        }
                      }}
                      className="min-w-0 flex-1 rounded-lg border bg-background px-3 py-1.5 text-xs outline-none focus:border-ring"
                    />
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={!newEntry.trim()}
                      onClick={() => {
                        if (!newEntry.trim()) return
                        setMemoryEntries((prev) => [...prev, newEntry.trim()])
                        setNewEntry('')
                      }}
                    >
                      <Plus className="mr-1 size-3.5" />添加
                    </Button>
                  </div>

                  <div className="max-h-52 space-y-1.5 overflow-y-auto rounded-xl border bg-muted/15 p-2">
                    {memoryEntries.length === 0 ? (
                      <p className="py-6 text-center text-xs text-muted-foreground">
                        暂无长期记忆。只有你主动添加或从消息确认保存的条目才会写入 MEMORY.md。
                      </p>
                    ) : (
                      memoryEntries.map((entry, idx) => (
                        <div key={idx} className="flex items-center gap-1.5 rounded-lg border bg-background px-2.5 py-1.5">
                          <input
                            aria-label={`记忆条目 ${idx + 1}`}
                            value={entry}
                            onChange={(e) => {
                              const next = [...memoryEntries]
                              next[idx] = e.target.value
                              setMemoryEntries(next)
                            }}
                            className="min-w-0 flex-1 bg-transparent text-xs outline-none"
                          />
                          <button
                            type="button"
                            title="上移"
                            disabled={idx === 0}
                            onClick={() => {
                              const next = [...memoryEntries]
                              ;[next[idx - 1], next[idx]] = [next[idx], next[idx - 1]]
                              setMemoryEntries(next)
                            }}
                            className="rounded p-1 text-muted-foreground hover:bg-muted disabled:opacity-30"
                          >
                            <ArrowUp className="size-3" />
                          </button>
                          <button
                            type="button"
                            title="下移"
                            disabled={idx === memoryEntries.length - 1}
                            onClick={() => {
                              const next = [...memoryEntries]
                              ;[next[idx + 1], next[idx]] = [next[idx], next[idx + 1]]
                              setMemoryEntries(next)
                            }}
                            className="rounded p-1 text-muted-foreground hover:bg-muted disabled:opacity-30"
                          >
                            <ArrowDown className="size-3" />
                          </button>
                          <button
                            type="button"
                            title="删除此条"
                            onClick={() => setMemoryEntries((prev) => prev.filter((_, i) => i !== idx))}
                            className="rounded p-1 text-muted-foreground hover:text-destructive"
                          >
                            <Trash2 className="size-3" />
                          </button>
                        </div>
                      ))
                    )}
                  </div>

                  {memoryConflict && (
                    <div role="alert" className="space-y-2 rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 text-xs">
                      <p className="font-medium text-amber-700 dark:text-amber-300">
                        长期记忆发生并发修改（最新为 v{memoryConflict.revision}），你的本地草稿已保留。
                      </p>
                      <div className="flex gap-2">
                        <Button
                          type="button"
                          size="xs"
                          variant="outline"
                          onClick={() => {
                            setMemoryEntries(parseEntries(memoryConflict.content ?? ''))
                            setMemoryRevision(memoryConflict.revision)
                            setMemoryConflict(null)
                            setError('')
                          }}
                        >
                          <RefreshCw className="mr-1 size-3" />加载最新版本
                        </Button>
                        <Button
                          type="button"
                          size="xs"
                          variant="secondary"
                          onClick={() => {
                            setMemoryRevision(memoryConflict.revision)
                            setMemoryConflict(null)
                            setError('')
                          }}
                        >
                          保留草稿并基于 v{memoryConflict.revision} 保存
                        </Button>
                      </div>
                    </div>
                  )}

                  {confirmClear && (
                    <div className="space-y-2 rounded-xl border border-destructive/40 bg-destructive/5 p-3 text-xs">
                      <div className="flex items-start gap-2 text-destructive">
                        <AlertTriangle className="mt-0.5 size-4 shrink-0" />
                        <div>
                          <p className="font-medium">确认清空全部长期记忆？</p>
                          <p className="mt-0.5 text-[11px] text-muted-foreground">
                            清空将写入空 MEMORY.md 并使旧供应商线程失效，仅影响后续请求；已存在的聊天记录、摘要、产物和第三方供应商历史不会被删除。
                          </p>
                        </div>
                      </div>
                      <div className="flex justify-end gap-2">
                        <Button type="button" size="xs" variant="ghost" onClick={() => setConfirmClear(false)}>取消</Button>
                        <Button
                          type="button"
                          size="xs"
                          variant="destructive"
                          disabled={busy}
                          onClick={() => void saveMemory([], '已清空全部长期记忆（历史聊天、摘要、产物与供应商留存不受影响）')}
                        >
                          确认清空
                        </Button>
                      </div>
                    </div>
                  )}

                  {(bot.memoryGrants?.length ?? 0) > 0 && (
                    <div className="space-y-1.5 border-t pt-2.5">
                      <div className="text-[11px] font-medium text-muted-foreground">已授权读取记忆的入口</div>
                      {bot.memoryGrants!.map((g) => (
                        <div key={`${g.scopeKind}:${g.scopeId}:${g.nodeId}`} className="flex items-center justify-between rounded-lg border px-2.5 py-1.5 text-xs">
                          <span className="truncate">
                            {g.scopeKind === 'group_chat' ? '群聊' : '编排节点'} · {g.scopeLabel ?? g.scopeId}
                          </span>
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => void revokeGrant(g.scopeKind, g.scopeId, g.nodeId)}
                            className="shrink-0 text-[11px] text-destructive hover:underline"
                          >
                            撤销授权
                          </button>
                        </div>
                      ))}
                    </div>
                  )}

                  <div className="flex items-center justify-between gap-2 border-t pt-3">
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="text-destructive hover:text-destructive"
                      disabled={busy}
                      onClick={() => setConfirmClear(true)}
                    >
                      清空全部记忆
                    </Button>
                    <Button type="button" size="sm" disabled={busy} onClick={() => void saveMemory()}>
                      {busy ? '保存中…' : '保存长期记忆'}
                    </Button>
                  </div>
                </div>
              )}

              {tab === 'runtime' && (
                <div className="space-y-4">
                  {bot.sourceKind === 'workflow' ? (
                    <div className="rounded-xl border bg-muted/20 p-3.5 text-xs text-muted-foreground">
                      此 Bot 由已发布的工作流副本驱动（ID: <code className="font-mono">{bot.workflowId ?? '已失效'}</code>）。
                      模型与推理强度由编排画布中的各节点分别配置。
                    </div>
                  ) : (
                    <>
                      <div className="space-y-1.5">
                        <div className="text-xs font-medium text-muted-foreground">默认智能体与模型</div>
                        <BotAgentPicker
                          targets={targets}
                          selected={selectedTarget}
                          choice={choice}
                          onChange={setChoice}
                        />
                        <p className="text-[11px] text-muted-foreground">
                          新私聊使用默认智能体，已有私聊保留各自的智能体。切换后仍保留 Bot 身份和长期记忆。
                        </p>
                      </div>
                      <div className="flex justify-end">
                        <Button type="button" size="sm" disabled={busy} onClick={() => void saveRuntime()}>
                          {busy ? '保存中…' : '保存执行配置'}
                        </Button>
                      </div>
                    </>
                  )}
                </div>
              )}

              {statusMessage && <p role="status" className="text-xs text-emerald-600 dark:text-emerald-400">{statusMessage}</p>}
              {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
            </>
          )}
        </div>
      </DialogContent>
    </Dialog>
  )
}
