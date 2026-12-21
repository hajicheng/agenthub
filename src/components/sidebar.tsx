'use client'

import { Archive, ArchiveRestore, BarChart3, Bot, BotMessageSquare, ChevronDown, ChevronRight, Layers, MessageSquare, PanelLeftClose, Pin, PinOff, Plus, Search, Settings as SettingsIcon, Sparkles, Trash2, Workflow } from 'lucide-react'
import dynamic from 'next/dynamic'
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'

import { BotGroupDialog, GroupAvatar } from '@/components/bots/bot-group'
import { BotAvatar } from '@/components/bots/bot-avatar'
import { AgentAvatar } from '@/components/agent-avatar'
import { providerIcon } from '@/components/workflow/provider-logo'
import { ThemeToggle } from '@/components/theme-toggle'
import { Avatar, AvatarFallback } from '@/components/ui/avatar'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { ScrollArea } from '@/components/ui/scroll-area'
import {
  deleteConversation as deleteConversationAPI,
  fetchAgents,
  fetchConversations,
  renameConversation as renameConversationAPI,
  toggleArchiveConversation as toggleArchiveConversationAPI,
  togglePinConversation as togglePinConversationAPI,
} from '@/lib/api'
import { createInitialHydrator, type InitialHydrator } from '@/lib/startup-hydration'
import { subscribeUiCommand } from '@/lib/ui-command-events'
import { fetchWorkflowProviders } from '@/lib/ws/workflow-ws-service'
import { cn } from '@/lib/utils'
import type { AgentRow, ConversationRow } from '@/db/schema'
import { useAppStore, useConversationList, useUnreadCount, type SidebarMode } from '@/stores/app-store'
import { useSearchStore } from '@/stores/search-store'

const AgentLibrary = dynamic(
  () => import('@/components/agent-library').then((m) => m.AgentLibrary),
  { ssr: false },
)
const ArtifactLibrary = dynamic(
  () => import('@/components/artifact-library').then((m) => m.ArtifactLibrary),
  { ssr: false },
)
const BotCreateDialog = dynamic(() => import('@/components/bots/bot-create-dialog').then((m) => m.BotCreateDialog))

const NewConversationDialog = dynamic(
  () => import('@/components/new-conversation-dialog').then((m) => m.NewConversationDialog),
  { ssr: false },
)
const SettingsDialog = dynamic(
  () => import('@/components/settings-dialog').then((m) => m.SettingsDialog),
  { ssr: false },
)

type Mode = SidebarMode

export function Sidebar() {
  const mobileOpen = useAppStore((s) => s.mobileSidebarOpen)
  const setMobileSidebarOpen = useAppStore((s) => s.setMobileSidebarOpen)
  const conversations = useConversationList()
  const activeId = useAppStore((s) => s.activeConversationId)
  const setActive = useAppStore((s) => s.setActiveConversation)
  const setConversations = useAppStore((s) => s.setConversations)
  const setAgents = useAppStore((s) => s.setAgents)
  const agents = useAppStore((s) => s.agents)
  const streamConnected = useAppStore((s) => s.streamConnected)
  const removeConversation = useAppStore((s) => s.removeConversation)
  const upsertConversation = useAppStore((s) => s.upsertConversation)

  const mode = useAppStore((s) => s.sidebarMode)
  const setMode = useAppStore((s) => s.setSidebarMode)
  const collapsed = useAppStore((s) => s.sidebarCollapsed)
  const setCollapsed = useAppStore((s) => s.setSidebarCollapsed)
  const openSearch = useSearchStore((s) => s.openSearch)
  const [dialogOpen, setDialogOpen] = useState(false)
  const [groupOpen, setGroupOpen] = useState(false)
  const [botDialogOpen, setBotDialogOpen] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [deleteTargetId, setDeleteTargetId] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [renamingId, setRenamingId] = useState<string | null>(null)
  const [showRecent, setShowRecent] = useState(true)
  const [showArchived, setShowArchived] = useState(false)

  const hasMiddlePanel = mode === 'bots' || mode === 'conversations' || mode === 'artifacts' || mode === 'agents'
  const showMiddlePanel = hasMiddlePanel && !collapsed

  const handleSelectMode = (nextMode: Mode) => {
    const nextHasPanel =
      nextMode === 'bots' || nextMode === 'conversations' || nextMode === 'artifacts' || nextMode === 'agents'
    if (nextHasPanel) {
      if (mode === nextMode) {
        setCollapsed(!collapsed)
      } else {
        setMode(nextMode)
        setCollapsed(false)
      }
      return
    }
    setMode(mode === nextMode ? 'conversations' : nextMode)
  }

  const activeConversations = useMemo(
    () => conversations.filter((c) => !c.archived && !c.isBot),
    [conversations],
  )
  const bots = conversations.filter((c) => c.isBot && !c.archived)
  const individuals = bots.filter(c => !c.botGroup)
  const groups = bots.filter(c => c.botGroup)
  const archivedConversations = useMemo(
    () => conversations.filter((c) => c.archived && !!c.isBot === (mode === 'bots')),
    [conversations, mode],
  )

  const handleTogglePin = async (convId: string) => {
    try {
      const updated = await togglePinConversationAPI(convId)
      upsertConversation(updated)
    } catch (err) {
      console.error('[Sidebar] toggle pin failed', err)
    }
  }

  const handleToggleArchive = async (convId: string) => {
    try {
      const updated = await toggleArchiveConversationAPI(convId)
      upsertConversation(updated)
    } catch (err) {
      console.error('[Sidebar] toggle archive failed', err)
    }
  }

  const finishRename = async (convId: string, currentTitle: string, next: string) => {
    const trimmed = next.trim()
    setRenamingId(null)
    if (!trimmed || trimmed === currentTitle) return
    try {
      const updated = await renameConversationAPI(convId, trimmed)
      upsertConversation(updated)
    } catch (err) {
      console.error('[Sidebar] rename failed', err)
    }
  }

  const initialHydratorsRef = useRef<InitialHydrator[]>([])

  useEffect(() => {
    const conversationsHydrator = createInitialHydrator({
      load: async () => {
        const list = await fetchConversations()
        setConversations(list)
      },
      onError: (err) => console.error('[Sidebar] fetchConversations failed, retrying', err),
    })

    const agentsHydrator = createInitialHydrator({
      load: async () => {
        const list = await fetchAgents()
        setAgents(list)
        if (!list.some((agent) => agent.providerInstanceId)) return
        try {
          const { instances, externalCatalog } = await fetchWorkflowProviders()
          const providerIcons = Object.fromEntries(instances.map(({ id, driverKind }) => {
            const entry = externalCatalog.find((item) => item.providerInstanceId === id)
            return [id, providerIcon(driverKind, entry?.acpAgentId)]
          }))
          useAppStore.setState({ providerIcons })
        } catch (err) {
          console.error('[Sidebar] fetchWorkflowProviders failed', err)
        }
      },
      onError: (err) => console.error('[Sidebar] fetchAgents failed, retrying', err),
    })

    const hydrators = [conversationsHydrator, agentsHydrator]
    initialHydratorsRef.current = hydrators
    for (const hydrator of hydrators) {
      hydrator.trigger()
    }

    return () => {
      for (const hydrator of hydrators) {
        hydrator.dispose()
      }
      initialHydratorsRef.current = []
    }
  }, [setConversations, setAgents])

  useEffect(() => {
    if (!streamConnected) return
    for (const hydrator of initialHydratorsRef.current) {
      hydrator.trigger()
    }
  }, [streamConnected])

  useEffect(() => {
    return subscribeUiCommand((command) => {
      if (command === 'open-settings') {
        setSettingsOpen(true)
        return
      }
      if (command !== 'open-agents') return
      setCollapsed(false)
      setMode('agents')
      if (window.matchMedia('(max-width: 767px)').matches) {
        setMobileSidebarOpen(true)
      }
    })
  }, [setCollapsed, setMobileSidebarOpen, setMode])

  const deleteTarget = deleteTargetId ? conversations.find((c) => c.id === deleteTargetId) : null

  function renderConversation(c: ConversationRow) {
    return (
      <ConversationItem
        key={c.id}
        conversation={c}
        firstAgent={c.agentIds[0] ? agents[c.agentIds[0]] : null}
        isActive={activeId === c.id}
        isRenaming={renamingId === c.id}
        isArchived={c.archived}
        onActivate={() => {
          setActive(c.id)
          setMobileSidebarOpen(false)
        }}
        onTogglePin={() => void handleTogglePin(c.id)}
        onToggleArchive={() => void handleToggleArchive(c.id)}
        onStartRename={() => setRenamingId(c.id)}
        onFinishRename={(next) => void finishRename(c.id, c.title, next)}
        onRequestDelete={() => setDeleteTargetId(c.id)}
      />
    )
  }

  const confirmDelete = async () => {
    if (!deleteTargetId) return
    setDeleting(true)
    try {
      await deleteConversationAPI(deleteTargetId)
      removeConversation(deleteTargetId)
      setDeleteTargetId(null)
    } catch (err) {
      console.error('[Sidebar] delete failed', err)
    } finally {
      setDeleting(false)
    }
  }

  return (
    <>
      {/* 移动端遮罩 —— sidebar 抽屉打开时点击关闭 */}
      {mobileOpen && (
        <div
          className="fixed inset-0 z-30 bg-black/40 md:hidden"
          onClick={() => setMobileSidebarOpen(false)}
        />
      )}
      <aside
        className={cn(
          'flex shrink-0 overflow-hidden bg-sidebar text-sidebar-foreground transition-transform duration-200',
          // 移动端：固定定位抽屉，默认 -translate-x-full 隐藏；打开时滑入
          'max-md:fixed max-md:inset-y-0 max-md:left-0 max-md:z-40 max-md:max-w-[88vw]',
          mobileOpen ? 'max-md:translate-x-0' : 'max-md:-translate-x-full',
        )}
      >
        {/* 左栏：窄导航图标条（ekko-studio 风格，融入外层灰色框架） */}
        <nav
          aria-label="主导航"
          className="flex w-[52px] shrink-0 flex-col items-center bg-sidebar"
        >
          {/* 顶部品牌标识（对齐 46px 顶栏，支持 Electron 拖拽） */}
          <div className="drag-region flex h-[var(--workspace-topbar-height)] w-full shrink-0 items-center justify-center">
            <div
              className="no-drag flex size-8 items-center justify-center rounded-full bg-sidebar-primary text-xs font-bold text-sidebar-primary-foreground shadow-2xs select-none"
              title="AgentHub"
            >
              A
            </div>
          </div>

          {/* 主导航图标列表 */}
          <div className="flex flex-1 flex-col items-center gap-1.5 px-1.5 py-2">
            <RailButton
              active={mode === 'conversations'}
              onClick={() => handleSelectMode('conversations')}
              icon={<MessageSquare className="size-[18px]" />}
              label="对话"
            />
            <RailButton
              active={mode === 'bots'}
              onClick={() => handleSelectMode('bots')}
              icon={<BotMessageSquare className="size-[18px]" />}
              label="Bots"
            />
            <RailButton
              active={mode === 'orchestration'}
              onClick={() => handleSelectMode('orchestration')}
              icon={<Workflow className="size-[18px]" />}
              label="编排"
            />
            <RailButton
              active={mode === 'artifacts'}
              onClick={() => handleSelectMode('artifacts')}
              icon={<Layers className="size-[18px]" />}
              label="产物库"
            />
            <RailButton
              active={mode === 'agents'}
              onClick={() => handleSelectMode('agents')}
              icon={<Bot className="size-[18px]" />}
              label="Agents"
            />
            <RailButton
              active={mode === 'skills'}
              onClick={() => handleSelectMode('skills')}
              icon={<Sparkles className="size-[18px]" />}
              label="Skills"
            />
            <RailButton
              active={mode === 'analytics'}
              onClick={() => handleSelectMode('analytics')}
              icon={<BarChart3 className="size-[18px]" />}
              label="用量分析"
            />
          </div>

          {/* 底部工具图标：主题切换 / 设置 */}
          <div className="flex w-full shrink-0 flex-col items-center gap-1.5 px-1.5 py-2.5">
            <ThemeToggle className="size-9 rounded-lg text-muted-foreground hover:bg-sidebar-accent/70 hover:text-sidebar-foreground" />
            <Button
              size="icon"
              variant="ghost"
              className="group size-9 rounded-lg text-muted-foreground hover:bg-sidebar-accent/70 hover:text-sidebar-foreground"
              onClick={() => setSettingsOpen(true)}
              title="API 设置"
              aria-label="API 设置"
            >
              <SettingsIcon className="size-[18px] motion-safe:transition-transform motion-safe:duration-300 motion-safe:ease-out motion-safe:group-hover:rotate-45 motion-safe:group-active:scale-90" />
            </Button>
          </div>
        </nav>

        {/* 中栏：列表面板（会话 / 产物库 / Agents），可折叠 */}
        {showMiddlePanel && (
          <div className="flex w-[260px] shrink-0 flex-col overflow-hidden bg-sidebar">
            {/* 中栏顶栏（融入外层灰色框架，与右侧主区 46px 顶栏对齐） */}
            <div className="drag-region flex h-[var(--workspace-topbar-height)] shrink-0 items-center justify-between px-3">
              <div className="no-drag flex min-w-0 items-center gap-2">
                <Button
                  size="icon-sm"
                  variant="ghost"
                  className="group text-muted-foreground hover:bg-sidebar-accent hover:text-sidebar-foreground"
                  onClick={() => setCollapsed(true)}
                  aria-label="收起侧边栏"
                  title="收起"
                >
                  <span className="inline-flex motion-safe:transition-transform motion-safe:duration-200 motion-safe:ease-out motion-safe:group-hover:-translate-x-0.5 motion-safe:group-active:scale-90">
                    <PanelLeftClose className="size-4" />
                  </span>
                </Button>
                <span className="truncate text-sm font-medium text-sidebar-foreground select-none">
                  {mode === 'conversations' ? 'AgentHub' : mode === 'bots' ? 'Bots' : mode === 'artifacts' ? '产物库' : 'Agents'}
                </span>
              </div>
            </div>

            {/* 中栏内容区（白色圆角卡片左半区） */}
            <div className="flex min-h-0 flex-1 flex-col overflow-hidden border-r border-border/80 bg-background md:mb-2 md:rounded-l-xl md:border-y md:border-l">
              {mode === 'conversations' || mode === 'bots' ? (
                <>
                  {/* 搜索触发条 + 新建对话按钮 */}
                  <div className="flex shrink-0 items-center gap-1.5 px-3 pt-3 pb-1.5">
                    <button
                      type="button"
                      onClick={openSearch}
                      title="搜索消息内容 (⌘K)"
                      aria-label="搜索消息内容"
                      className="flex h-8 min-w-0 flex-1 items-center gap-2 rounded-lg bg-muted/75 px-2.5 text-xs text-muted-foreground transition hover:bg-muted hover:text-foreground"
                    >
                      <Search className="size-3.5 shrink-0" />
                      <span className="truncate">搜索</span>
                    </button>
                    {mode === 'conversations' && <Button
                      size="icon-sm"
                      variant="ghost"
                      className="size-8 shrink-0 rounded-lg text-muted-foreground hover:bg-sidebar-accent hover:text-sidebar-foreground"
                      onClick={() => setDialogOpen(true)}
                      title="新建对话"
                      aria-label="新建对话"
                    >
                      <Plus className="size-4" />
                    </Button>}
                  </div>

                  {/* 会话列表 */}
                  <ScrollArea className="min-h-0 flex-1">
                    {mode === 'bots' ? <>
                      <BotsSection count={individuals.length} onCreate={() => setBotDialogOpen(true)}>
                        {individuals.map(renderConversation)}
                      </BotsSection>
                      <BotsSection group count={groups.length} onCreate={() => setGroupOpen(true)}>
                        {groups.map(renderConversation)}
                      </BotsSection>
                    </> : (
                    <div className="px-2 py-1.5">
                      <button
                        type="button"
                        onClick={() => setShowRecent((v) => !v)}
                        className="mb-1 flex w-full items-center gap-1 rounded-md px-1.5 py-1 text-[11px] font-medium text-muted-foreground transition hover:text-foreground"
                      >
                        {showRecent ? (
                          <ChevronDown className="size-3" />
                        ) : (
                          <ChevronRight className="size-3" />
                        )}
                        <span>最近</span>
                        <span className="ml-0.5 tabular-nums opacity-70">{activeConversations.length}</span>
                      </button>
                      {showRecent && (
                        <div className="space-y-1">
                          {activeConversations.length === 0 ? (
                            <div className="px-3 py-8 text-center text-xs text-muted-foreground">
                              没有会话
                            </div>
                          ) : (
                            activeConversations.map(renderConversation)
                          )}
                        </div>
                      )}
                    </div>)}

                    {/* 已归档区：可折叠，展开后每项可取消归档 */}
                    {archivedConversations.length > 0 && (
                      <div className="border-t border-sidebar-border/60 px-2 py-1.5">
                        <button
                          type="button"
                          onClick={() => setShowArchived((v) => !v)}
                          className="flex w-full items-center gap-1.5 rounded-md px-1.5 py-1 text-[11px] font-medium text-muted-foreground transition hover:text-foreground"
                        >
                          {showArchived ? (
                            <ChevronDown className="size-3" />
                          ) : (
                            <ChevronRight className="size-3" />
                          )}
                          <Archive className="size-3" />
                          <span>已归档</span>
                          <span className="ml-auto tabular-nums opacity-70">{archivedConversations.length}</span>
                        </button>
                        {showArchived && (
                          <div className="mt-1 space-y-1">
                            {archivedConversations.map(renderConversation)}
                          </div>
                        )}
                      </div>
                    )}
                  </ScrollArea>
                </>
              ) : mode === 'artifacts' ? (
                <ArtifactLibrary />
              ) : mode === 'agents' ? (
                <AgentLibrary />
              ) : null}
            </div>
          </div>
        )}

        {dialogOpen && <NewConversationDialog open={dialogOpen} onOpenChange={setDialogOpen} />}
        {groupOpen && <BotGroupDialog bots={individuals} close={() => setGroupOpen(false)} />}
        {botDialogOpen && <BotCreateDialog onOpenChange={setBotDialogOpen} />}
        {settingsOpen && <SettingsDialog open={settingsOpen} onOpenChange={setSettingsOpen} />}

        {!!deleteTargetId && (
          <Dialog open={!!deleteTargetId} onOpenChange={(open) => !open && setDeleteTargetId(null)}>
            <DialogContent>
              <DialogHeader>
                <DialogTitle>删除会话</DialogTitle>
                <DialogDescription>
                  确定要删除「{deleteTarget?.title}」吗？该会话的所有消息、产物和工作区都会一并清除，无法恢复。
                </DialogDescription>
              </DialogHeader>
              <DialogFooter>
                <Button variant="outline" onClick={() => setDeleteTargetId(null)}>
                  取消
                </Button>
                <Button
                  variant="default"
                  className="bg-red-600 hover:bg-red-700"
                  onClick={() => void confirmDelete()}
                  disabled={deleting}
                >
                  {deleting ? '删除中...' : '删除'}
                </Button>
              </DialogFooter>
            </DialogContent>
          </Dialog>
        )}
      </aside>
    </>
  )
}

function BotsSection({ count, onCreate, children, group }: { group?: boolean; count: number; onCreate: () => void; children: ReactNode }) {
  const [showBots, setShowBots] = useState(true)
  return (
    <section aria-label={group ? 'Bot 群聊' : 'Bots'} className="mx-2 border-b border-border/60 pb-1.5 pt-1">
      <div className="flex items-center">
        <button type="button" aria-expanded={showBots} onClick={() => setShowBots((v) => !v)}
          className="flex flex-1 items-center gap-1 px-1.5 py-1 text-[11px] font-medium text-muted-foreground hover:text-foreground">
          {showBots ? <ChevronDown className="size-3" /> : <ChevronRight className="size-3" />}
          {group ? '群聊' : 'Bots'} <span className="ml-0.5 tabular-nums opacity-70">{count}</span>
        </button>
        <Button size="icon-sm" variant="ghost" className="size-7 text-muted-foreground"
          aria-label={group ? '新建 Bot 群聊' : '新建 Bot'} title={group ? '新建 Bot 群聊' : '新建 Bot'} onClick={() => { setShowBots(true); onCreate() }}>
          <Plus className="size-3.5" />
        </Button>
      </div>
      {showBots && (count ? <div className="space-y-1">{children}</div> :
        <button type="button" onClick={() => onCreate()}
          className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-xs text-muted-foreground hover:bg-muted hover:text-foreground">
          <Bot className="size-4" /> {group ? '创建群聊' : '创建第一个 Bot'}
        </button>)}
    </section>
  )
}

function ConversationItem({
  conversation,
  firstAgent,
  isActive,
  isRenaming,
  isArchived = false,
  onActivate,
  onTogglePin,
  onToggleArchive,
  onStartRename,
  onFinishRename,
  onRequestDelete,
}: {
  conversation: ConversationRow
  firstAgent: AgentRow | null
  isActive: boolean
  isRenaming: boolean
  isArchived?: boolean
  onActivate: () => void
  onTogglePin: () => void
  onToggleArchive: () => void
  onStartRename: () => void
  onFinishRename: (next: string) => void | Promise<void>
  onRequestDelete: () => void
}) {
  const isPinned = !!conversation.pinnedAt
  const unread = useUnreadCount(conversation.id)
  const workflowActive = useAppStore((state) => Object.values(state.workflowRuns).some((run) =>
    run.conversationId === conversation.id && ['queued', 'running', 'waiting_approval'].includes(run.status)))
  return (
    <div
      className={cn(
        'group flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 transition hover:bg-sidebar-accent/70',
        isActive && 'bg-sidebar-accent text-sidebar-accent-foreground',
        isPinned && !isActive && 'bg-amber-50/40 dark:bg-amber-950/10',
      )}
    >
      <button
        type="button"
        onClick={onActivate}
        onDoubleClick={(e) => {
          e.stopPropagation()
          onStartRename()
        }}
        title="双击重命名"
        className="flex min-w-0 flex-1 items-center gap-2.5 text-left"
        disabled={isRenaming}
      >
        <div className="relative">
          {conversation.botGroup ? <GroupAvatar group={conversation.botGroup} /> : conversation.isBot ? (
            <BotAvatar avatar={conversation.botProfile?.avatar} className="size-8 rounded-xl" />
          ) : firstAgent ? (
            <AgentAvatar agent={firstAgent} size="sm" />
          ) : (
            <Avatar className="size-7 shrink-0">
              <AvatarFallback className="text-[11px]">?</AvatarFallback>
            </Avatar>
          )}
          {unread > 0 && !isActive && (
            <span className="absolute -right-1 -top-1 inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-red-500 px-1 text-[10px] font-medium leading-none text-white">
              {unread > 99 ? '99+' : unread}
            </span>
          )}
        </div>
        <div className="min-w-0 flex-1">
          {isRenaming ? (
            <RenameInput
              key={conversation.id}
              initial={conversation.title}
              onCommit={(next) => onFinishRename(next)}
              onCancel={() => onFinishRename(conversation.title)}
            />
          ) : (
            <div className="flex items-center gap-1">
              {isPinned && <Pin className="size-3 shrink-0 fill-amber-400 text-amber-500" />}
              <div className="truncate text-[13px] font-medium leading-4">{conversation.title}</div>
              {workflowActive && <span className="size-1.5 shrink-0 rounded-full bg-emerald-500" title="工作流运行中" aria-label="工作流运行中" />}
            </div>
          )}
          <div className="truncate text-[11px] leading-3.5 text-muted-foreground">
            {conversation.botGroup ? conversation.botGroup.members.map(m => m.name).join('、') : conversation.isBot
              ? conversation.botProfile?.purpose || (conversation.workflowId ? '编排 Bot' : `Bot · ${firstAgent?.name ?? 'Agent'}`)
              : `${conversation.mode === 'single' ? '单聊' : '群聊'} · ${conversation.agentIds.length} 位 Agent`}
          </div>
        </div>
      </button>
      {!isRenaming && (
        <div className="flex items-center gap-1 opacity-0 transition group-hover:opacity-100">
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation()
              onTogglePin()
            }}
            title={isPinned ? '取消置顶' : '置顶'}
            className={cn(
              'transition-colors',
              isPinned ? 'text-amber-500 hover:text-amber-600' : 'hover:text-amber-500',
            )}
          >
            {isPinned ? <PinOff className="size-3.5" /> : <Pin className="size-3.5" />}
          </button>
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation()
              onToggleArchive()
            }}
            title={isArchived ? '取消归档' : '归档'}
            className="transition-colors hover:text-sky-500"
          >
            {isArchived ? <ArchiveRestore className="size-3.5" /> : <Archive className="size-3.5" />}
          </button>
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation()
              onRequestDelete()
            }}
            title="删除会话"
            className="transition-colors hover:text-red-600"
          >
            <Trash2 className="size-3.5" />
          </button>
        </div>
      )}
    </div>
  )
}

function RenameInput({
  initial,
  onCommit,
  onCancel,
}: {
  initial: string
  onCommit: (next: string) => void
  onCancel: () => void
}) {
  const [draft, setDraft] = useState(initial)
  const ref = useRef<HTMLInputElement>(null)

  useEffect(() => {
    ref.current?.focus()
    ref.current?.select()
  }, [])

  return (
    <input
      ref={ref}
      value={draft}
      onChange={(e) => setDraft(e.target.value)}
      onClick={(e) => e.stopPropagation()}
      onBlur={() => onCommit(draft)}
      onKeyDown={(e) => {
        if (e.key === 'Enter') {
          e.preventDefault()
          onCommit(draft)
        } else if (e.key === 'Escape') {
          e.preventDefault()
          onCancel()
        }
      }}
      maxLength={100}
      className="w-full rounded border border-primary/40 bg-background px-1.5 py-0 text-[13px] font-medium leading-4 outline-none ring-2 ring-primary/30"
    />
  )
}

function RailButton({
  active,
  onClick,
  icon,
  label,
}: {
  active: boolean
  onClick: () => void
  icon: React.ReactNode
  label: string
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={label}
      aria-label={label}
      aria-pressed={active}
      className={cn(
        'flex size-9 items-center justify-center rounded-lg transition',
        active
          ? 'bg-sidebar-accent text-sidebar-accent-foreground shadow-2xs'
          : 'text-muted-foreground hover:bg-sidebar-accent/70 hover:text-sidebar-foreground',
      )}
    >
      {icon}
    </button>
  )
}
