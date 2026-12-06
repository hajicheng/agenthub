'use client'

import {
  ChevronDown,
  FolderInput,
  FolderOpen,
  GitBranch,
  HelpCircle,
  MoreHorizontal,
  Plus,
  RefreshCw,
  Search,
  Settings2,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'

import { AddSkillDialog, type AddSkillMode } from '@/components/skills/AddSkillDialog'
import { SkillDiscoverPanel } from '@/components/skills/SkillDiscoverPanel'
import { SkillEditorDrawer } from '@/components/skills/SkillEditorDrawer'
import { SkillReposDialog } from '@/components/skills/SkillReposDialog'
import { SkillsMatrixTable } from '@/components/skills/SkillsMatrixTable'
import { UnmanagedSkillsBanner } from '@/components/skills/UnmanagedSkillsBanner'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip'
import { openSsotDir } from '@/lib/skills-api'
import { useSkillsStore, type SourceFilter, type TargetGroup } from '@/stores/skills-store'

export function SkillsWorkspace() {
  const ssotDir = useSkillsStore((s) => s.ssotDir)
  const targets = useSkillsStore((s) => s.targets)
  const skills = useSkillsStore((s) => s.skills)
  const activeTab = useSkillsStore((s) => s.activeTab)
  const setActiveTab = useSkillsStore((s) => s.setActiveTab)
  const targetGroup = useSkillsStore((s) => s.targetGroup)
  const setTargetGroup = useSkillsStore((s) => s.setTargetGroup)
  const searchQuery = useSkillsStore((s) => s.searchQuery)
  const setSearchQuery = useSkillsStore((s) => s.setSearchQuery)
  const targetFilter = useSkillsStore((s) => s.targetFilter)
  const setTargetFilter = useSkillsStore((s) => s.setTargetFilter)
  const sourceFilter = useSkillsStore((s) => s.sourceFilter)
  const setSourceFilter = useSkillsStore((s) => s.setSourceFilter)
  const selectedSkillIds = useSkillsStore((s) => s.selectedSkillIds)
  const clearSelection = useSkillsStore((s) => s.clearSelection)
  const batchToggle = useSkillsStore((s) => s.batchToggle)
  const batchRemoveSkills = useSkillsStore((s) => s.batchRemoveSkills)

  const loading = useSkillsStore((s) => s.loading)
  const checkingUpdates = useSkillsStore((s) => s.checkingUpdates)
  const syncingAll = useSkillsStore((s) => s.syncingAll)
  const error = useSkillsStore((s) => s.error)
  const notice = useSkillsStore((s) => s.notice)
  const clearMessages = useSkillsStore((s) => s.clearMessages)
  const setError = useSkillsStore((s) => s.setError)

  const loadOverview = useSkillsStore((s) => s.loadOverview)
  const syncAll = useSkillsStore((s) => s.syncAll)
  const checkUpdates = useSkillsStore((s) => s.checkUpdates)

  const [addDialogOpen, setAddDialogOpen] = useState(false)
  const [addInitialMode, setAddInitialMode] = useState<AddSkillMode>('create')
  const [reposDialogOpen, setReposDialogOpen] = useState(false)
  const [batchTargetId, setBatchTargetId] = useState('agenthub-builtin')
  const [batchBusy, setBatchBusy] = useState(false)

  useEffect(() => {
    void loadOverview()
  }, [loadOverview])

  useEffect(() => {
    if (!notice) return
    const timer = setTimeout(() => {
      useSkillsStore.getState().setNotice(null)
    }, 4000)
    return () => clearTimeout(timer)
  }, [notice])

  const visibleTargets = useMemo(() => {
    if (targetGroup === 'agents') {
      return targets.filter((t) => t.kind === 'agent' || t.kind === 'agenthub_builtin')
    }
    if (targetGroup === 'cli') {
      return targets.filter((t) => t.kind === 'local_cli' || t.kind === 'provider_instance')
    }
    return targets
  }, [targets, targetGroup])

  const filteredSkills = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    return skills.filter((sk) => {
      if (sourceFilter === 'local' && sk.sourceType === 'git') return false
      if (sourceFilter === 'git' && sk.sourceType !== 'git') return false
      if (targetFilter !== 'all' && !sk.deployments[targetFilter]?.enabled) return false
      if (!q) return true
      return (
        sk.name.toLowerCase().includes(q) ||
        sk.slug.toLowerCase().includes(q) ||
        sk.description.toLowerCase().includes(q) ||
        (sk.repoName?.toLowerCase().includes(q) ?? false) ||
        (sk.repoUrl?.toLowerCase().includes(q) ?? false)
      )
    })
  }, [skills, searchQuery, sourceFilter, targetFilter])

  const openAddDialog = (mode: AddSkillMode) => {
    setAddInitialMode(mode)
    setAddDialogOpen(true)
  }

  const handleOpenSsot = async () => {
    try {
      await openSsotDir()
    } catch (err) {
      setError(err instanceof Error ? err.message : '打开 SSOT 目录失败')
    }
  }

  const handleBatchToggle = async (enabled: boolean) => {
    if (selectedSkillIds.length === 0 || !batchTargetId) return
    setBatchBusy(true)
    try {
      await batchToggle(selectedSkillIds, batchTargetId, enabled)
    } finally {
      setBatchBusy(false)
    }
  }

  const handleBatchDelete = async () => {
    if (selectedSkillIds.length === 0) return
    setBatchBusy(true)
    try {
      await batchRemoveSkills(selectedSkillIds)
    } finally {
      setBatchBusy(false)
    }
  }

  return (
    <TooltipProvider delay={200}>
      <main className="relative flex min-w-0 flex-1 flex-col overflow-hidden bg-background">
        {/* Top bar (pr-36 reserves space for Electron window controls on Windows) */}
        <header className="drag-region flex h-[var(--workspace-topbar-height)] shrink-0 items-center justify-between gap-4 border-b border-border px-5 pr-36">
          <div className="no-drag flex items-center gap-2">
            <Sparkles className="size-4 text-primary" />
            <h1 className="text-sm font-semibold">Skills</h1>
            <Tooltip>
              <TooltipTrigger
                render={
                  <button
                    type="button"
                    className="inline-flex size-5 items-center justify-center rounded-full text-muted-foreground hover:bg-muted hover:text-foreground"
                    aria-label="SSOT 同步机制说明"
                  >
                    <HelpCircle className="size-3.5" />
                  </button>
                }
              />
              <TooltipContent side="bottom" className="max-w-xs">
                所有受管 Skill 统一存储于 AgentHub SSOT 中心仓（{ssotDir || '.agenthub-data/skills'}），
                勾选目标工具后自动通过目录联接（Windows Junction）/ 软链接（POSIX Symlink）同步分发，修改一处全局生效。
              </TooltipContent>
            </Tooltip>
          </div>

          <div className="no-drag flex items-center gap-2">
            <DropdownMenu>
              <DropdownMenuTrigger
                render={
                  <Button size="sm">
                    <Plus className="mr-1.5 size-3.5" />
                    添加 Skill
                    <ChevronDown className="ml-1 size-3.5 opacity-80" />
                  </Button>
                }
              />
              <DropdownMenuContent align="end" className="w-48">
                <DropdownMenuItem onClick={() => openAddDialog('create')}>
                  <Plus className="size-3.5" />
                  新建空白 Skill
                </DropdownMenuItem>
                <DropdownMenuItem onClick={() => openAddDialog('import_dir')}>
                  <FolderInput className="size-3.5" />
                  导入本地目录
                </DropdownMenuItem>
                <DropdownMenuItem onClick={() => openAddDialog('install_git')}>
                  <GitBranch className="size-3.5" />
                  从 Git 仓库安装
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>

            <DropdownMenu>
              <DropdownMenuTrigger
                render={
                  <Button size="icon-sm" variant="outline" aria-label="更多操作">
                    <MoreHorizontal className="size-4" />
                  </Button>
                }
              />
              <DropdownMenuContent align="end" className="w-48">
                <DropdownMenuItem onClick={() => setReposDialogOpen(true)}>
                  <Settings2 className="size-3.5" />
                  管理仓库源
                </DropdownMenuItem>
                <DropdownMenuItem onClick={() => void handleOpenSsot()}>
                  <FolderOpen className="size-3.5" />
                  打开 SSOT 目录
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuItem disabled={syncingAll} onClick={() => void syncAll()}>
                  <ShieldCheck className="size-3.5" />
                  {syncingAll ? '校验同步中...' : '全量同步校验'}
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </header>

        {/* Scrollable body */}
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
          <div className="mx-auto max-w-[1440px] space-y-4 pb-16">
            {/* Secondary tabs + search */}
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="inline-flex items-center rounded-lg bg-muted p-1">
                <button
                  type="button"
                  onClick={() => setActiveTab('installed')}
                  className={`rounded-md px-3 py-1 text-xs font-medium transition ${
                    activeTab === 'installed'
                      ? 'bg-background text-foreground shadow-2xs'
                      : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  已安装 <span className="ml-1 tabular-nums opacity-75">{skills.length}</span>
                </button>
                <button
                  type="button"
                  onClick={() => setActiveTab('discover')}
                  className={`rounded-md px-3 py-1 text-xs font-medium transition ${
                    activeTab === 'discover'
                      ? 'bg-background text-foreground shadow-2xs'
                      : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  发现
                </button>
              </div>

              <div className="relative w-full max-w-xs">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
                <Input
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="搜索名称、目录、描述或仓库"
                  className="h-8 pl-8 text-xs"
                />
              </div>
            </div>

            {/* Feedback banners */}
            {(error || notice) && (
              <div
                className={`flex items-center justify-between rounded-lg border px-3 py-2 text-xs ${
                  error
                    ? 'border-destructive/40 bg-destructive/10 text-destructive'
                    : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
                }`}
              >
                <span>{error ?? notice}</span>
                <button
                  type="button"
                  onClick={clearMessages}
                  className="ml-2 opacity-70 hover:opacity-100"
                  aria-label="关闭提示"
                >
                  <X className="size-3.5" />
                </button>
              </div>
            )}

            {activeTab === 'installed' ? (
              <>
                {/* Filters + check updates */}
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <div className="inline-flex items-center rounded-md border border-input bg-muted/40 p-0.5 text-xs">
                      {(
                        [
                          { id: 'cli', label: '本机 CLI' },
                          { id: 'agents', label: '内置 Agent' },
                          { id: 'all', label: '全部目标' },
                        ] as Array<{ id: TargetGroup; label: string }>
                      ).map((opt) => (
                        <button
                          key={opt.id}
                          type="button"
                          onClick={() => setTargetGroup(opt.id)}
                          className={`rounded px-2 py-1 text-xs font-medium transition ${
                            targetGroup === opt.id
                              ? 'bg-background text-foreground shadow-2xs'
                              : 'text-muted-foreground hover:text-foreground'
                          }`}
                        >
                          {opt.label}
                        </button>
                      ))}
                    </div>

                    <select
                      value={targetFilter}
                      onChange={(e) => setTargetFilter(e.target.value)}
                      aria-label="按目标筛选"
                      className="h-8 rounded-md border border-input bg-background px-2.5 text-xs"
                    >
                      <option value="all">全部</option>
                      {visibleTargets.map((t) => (
                        <option key={t.id} value={t.id}>
                          已启用：{t.name} ({t.enabledCount})
                        </option>
                      ))}
                    </select>

                    <select
                      value={sourceFilter}
                      onChange={(e) => setSourceFilter(e.target.value as SourceFilter)}
                      aria-label="按来源筛选"
                      className="h-8 rounded-md border border-input bg-background px-2.5 text-xs"
                    >
                      <option value="all">全部来源</option>
                      <option value="local">本地 / 已导入</option>
                      <option value="git">远程仓库</option>
                    </select>
                  </div>

                  <div className="flex items-center gap-2">
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={checkingUpdates}
                      onClick={() => void checkUpdates()}
                    >
                      <RefreshCw
                        className={`mr-1.5 size-3.5 ${checkingUpdates ? 'animate-spin' : ''}`}
                      />
                      {checkingUpdates ? '检查中...' : '检查更新'}
                    </Button>
                  </div>
                </div>

                {/* Unmanaged banner */}
                <UnmanagedSkillsBanner />

                {/* Matrix table */}
                {loading && skills.length === 0 ? (
                  <div className="rounded-xl border border-border py-16 text-center text-xs text-muted-foreground">
                    正在加载 Skills...
                  </div>
                ) : (
                  <SkillsMatrixTable skills={filteredSkills} targets={visibleTargets} />
                )}
              </>
            ) : (
              <SkillDiscoverPanel onOpenRepos={() => setReposDialogOpen(true)} />
            )}
          </div>
        </div>

        {/* Floating batch action bar */}
        {activeTab === 'installed' && selectedSkillIds.length > 0 && (
          <div className="absolute bottom-4 left-1/2 z-30 flex -translate-x-1/2 items-center gap-2 rounded-xl border border-border bg-popover px-3 py-2 text-xs shadow-lg">
            <span className="font-medium">已选 {selectedSkillIds.length} 项</span>
            <select
              value={batchTargetId}
              onChange={(e) => setBatchTargetId(e.target.value)}
              className="h-7 rounded-md border border-input bg-background px-2 text-xs"
            >
              {targets.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </select>
            <Button
              size="sm"
              variant="default"
              className="h-7 px-2.5 text-xs"
              disabled={batchBusy}
              onClick={() => void handleBatchToggle(true)}
            >
              批量启用
            </Button>
            <Button
              size="sm"
              variant="outline"
              className="h-7 px-2.5 text-xs"
              disabled={batchBusy}
              onClick={() => void handleBatchToggle(false)}
            >
              批量停用
            </Button>
            <Button
              size="sm"
              variant="destructive"
              className="h-7 px-2.5 text-xs"
              disabled={batchBusy}
              onClick={() => void handleBatchDelete()}
            >
              <Trash2 className="mr-1 size-3" />
              批量删除
            </Button>
            <Button
              size="icon-sm"
              variant="ghost"
              className="size-7"
              onClick={clearSelection}
              aria-label="取消选择"
            >
              <X className="size-3.5" />
            </Button>
          </div>
        )}

        {/* Modals & Drawers */}
        {addDialogOpen && (
          <AddSkillDialog
            open={addDialogOpen}
            initialMode={addInitialMode}
            onOpenChange={setAddDialogOpen}
          />
        )}
        <SkillReposDialog open={reposDialogOpen} onOpenChange={setReposDialogOpen} />
        <SkillEditorDrawer />
      </main>
    </TooltipProvider>
  )
}
