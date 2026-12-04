'use client'

import { Archive, ArchiveRestore, BarChart3, Bot, ChevronDown, ChevronRight, Layers, MessageSquare, PanelLeftClose, PanelLeftOpen, Pencil, Pin, PinOff, Plus, Search, Settings as SettingsIcon, Trash2, Workflow, X } from 'lucide-react'
import dynamic from 'next/dynamic'
import { useEffect, useMemo, useRef, useState } from 'react'

import { AgentAvatar } from '@/components/agent-avatar'
import { GlobalSearchTrigger } from '@/components/global-search-trigger'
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
import { subscribeUiCommand } from '@/lib/ui-command-events'
import { cn } from '@/lib/utils'
import type { AgentRow, ConversationRow } from '@/db/schema'
import { useAppStore, useConversationList, useUnreadCount, type SidebarMode } from '@/stores/app-store'

const AgentLibrary = dynamic(
  () => import('@/components/agent-library').then((m) => m.AgentLibrary),
  { ssr: false },
)
const ArtifactLibrary = dynamic(
  () => import('@/components/artifact-library').then((m) => m.ArtifactLibrary),
  { ssr: false },
)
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
  const removeConversation = useAppStore((s) => s.removeConversation)
  const upsertConversation = useAppStore((s) => s.upsertConversation)

  const mode = useAppStore((s) => s.sidebarMode)
  const setMode = useAppStore((s) => s.setSidebarMode)
  const [dialogOpen, setDialogOpen] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [collapsed, setCollapsed] = useState(false)
  const [deleteTargetId, setDeleteTargetId] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [renamingId, setRenamingId] = useState<string | null>(null)
  const [search, setSearch] = useState('')
  const [showArchived, setShowArchived] = useState(false)

  const activeConversations = useMemo(
    () => conversations.filter((c) => !c.archived),
    [conversations],
  )
  const archivedConversations = useMemo(
    () => conversations.filter((c) => c.archived),
    [conversations],
  )

  const filteredConversations = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return activeConversations
    return activeConversations.filter((c) => c.title.toLowerCase().includes(q))
  }, [activeConversations, search])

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

  useEffect(() => {
    fetchConversations().then(setConversations).catch(console.error)
    fetchAgents().then(setAgents).catch(console.error)
  }, [setConversations, setAgents])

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
  }, [setMobileSidebarOpen, setMode])

  const deleteTarget = deleteTargetId ? conversations.find((c) => c.id === deleteTargetId) : null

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
          'flex shrink-0 flex-col overflow-hidden border-r border-sidebar-border bg-sidebar text-sidebar-foreground transition-[width,transform] duration-200',
          collapsed ? 'w-12' : 'w-64',
          // 移动端：固定定位抽屉，默认 -translate-x-full 隐藏；打开时滑入
          'max-md:fixed max-md:inset-y-0 max-md:left-0 max-md:z-40 max-md:w-64',
          mobileOpen ? 'max-md:translate-x-0' : 'max-md:-translate-x-full',
        )}
      >
      {/* Header — 对齐 t3code 单行 46px 顶栏（支持 Electron 拖拽） */}
      <div
        className={cn(
          'drag-region flex h-[var(--workspace-topbar-height)] shrink-0 items-center border-b border-sidebar-border/80',
          collapsed ? 'justify-center px-1' : 'justify-between px-3',
        )}
      >
        {!collapsed && (
          <div className="no-drag flex min-w-0 items-baseline gap-1 text-sm tracking-tight select-none">
            <span className="font-semibold text-sidebar-foreground">Agent</span>
            <span className="font-medium text-muted-foreground">Hub</span>
          </div>
        )}
        <Button
          size="icon-sm"
          variant="ghost"
          className="no-drag group text-muted-foreground hover:bg-sidebar-accent hover:text-sidebar-foreground"
          onClick={() => setCollapsed((v) => !v)}
          aria-label={collapsed ? '展开侧边栏' : '收起侧边栏'}
          title={collapsed ? '展开' : '收起'}
        >
          <span
            className={cn(
              'inline-flex motion-safe:transition-transform motion-safe:duration-200 motion-safe:ease-out motion-safe:group-active:scale-90',
              collapsed
                ? 'motion-safe:group-hover:translate-x-0.5'
                : 'motion-safe:group-hover:-translate-x-0.5',
            )}
          >
            {collapsed ? <PanelLeftOpen className="size-4" /> : <PanelLeftClose className="size-4" />}
          </span>
        </Button>
      </div>

      {/* 导航区（t3code 紧凑列表行风格）*/}
      <div
        className={cn(
          'shrink-0 border-b border-sidebar-border/80',
          collapsed ? 'flex flex-col items-center gap-0.5 px-1 py-2' : 'flex flex-col gap-0.5 px-2 py-2',
        )}
      >
        <TabButton
          mode={mode}
          self="orchestration"
          collapsed={collapsed}
          onClick={() => setMode('orchestration')}
          icon={<Workflow className="size-4" />}
          label="编排"
        />
        <TabButton
          mode={mode}
          self="conversations"
          collapsed={collapsed}
          onClick={() => setMode('conversations')}
          icon={<MessageSquare className="size-4" />}
          label="对话"
        />
        <TabButton
          mode={mode}
          self="artifacts"
          collapsed={collapsed}
          onClick={() => setMode('artifacts')}
          icon={<Layers className="size-4" />}
          label="产物库"
        />
        <TabButton
          mode={mode}
          self="agents"
          collapsed={collapsed}
          onClick={() => setMode('agents')}
          icon={<Bot className="size-4" />}
          label="Agents"
        />
      </div>

      {/* 内容区按 mode 分发 */}
      <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
      {mode === 'conversations' ? (
        <>
          {/* New conversation button */}
          <div className={cn('shrink-0', collapsed ? 'flex justify-center py-2' : 'px-3 pt-3')}>
            {collapsed ? (
              <Button
                size="icon"
                variant="outline"
                onClick={() => setDialogOpen(true)}
                title="新建对话"
              >
                <Plus className="size-4" />
              </Button>
            ) : (
              <Button
                className="w-full justify-start gap-2"
                variant="outline"
                onClick={() => setDialogOpen(true)}
              >
                <Plus className="size-4" />
                新建对话
              </Button>
            )}
          </div>

          {/* Search box (only when not collapsed) */}
          {!collapsed && activeConversations.length > 0 && (
            <div className="shrink-0 flex items-center gap-2 px-3 pt-2 pb-2">
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute left-2 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
                <input
                  type="text"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="搜索会话…"
                  className="w-full rounded-md border bg-background py-1.5 pl-7 pr-7 text-xs outline-none transition focus:border-foreground/30"
                />
                {search && (
                  <button
                    type="button"
                    onClick={() => setSearch('')}
                    className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded p-0.5 text-muted-foreground hover:bg-accent hover:text-foreground"
                    title="清除"
                  >
                    <X className="size-3" />
                  </button>
                )}
              </div>
              <GlobalSearchTrigger />
            </div>
          )}

          {/* Conversation list */}
          <ScrollArea className="min-h-0 flex-1">
            <div className="space-y-1 p-2">
              {filteredConversations.length === 0
                ? !collapsed && (
                    <div className="px-3 py-8 text-center text-xs text-muted-foreground">
                      {search.trim() ? `没有匹配「${search.trim()}」的会话` : '没有会话'}
                    </div>
                  )
                : filteredConversations.map((c) => {
                    const firstAgent = c.agentIds[0] ? agents[c.agentIds[0]] : null
                    const isActive = activeId === c.id

                    if (collapsed) {
                      return (
                        <CollapsedItem
                          key={c.id}
                          conv={c}
                          firstAgent={firstAgent}
                          isActive={isActive}
                          onActivate={() => setActive(c.id)}
                        />
                      )
                    }

                    return (
                      <ConversationItem
                        key={c.id}
                        conversation={c}
                        firstAgent={firstAgent}
                        isActive={isActive}
                        isRenaming={renamingId === c.id}
                        onActivate={() => setActive(c.id)}
                        onTogglePin={() => void handleTogglePin(c.id)}
                        onToggleArchive={() => void handleToggleArchive(c.id)}
                        onStartRename={() => setRenamingId(c.id)}
                        onFinishRename={(next) => void finishRename(c.id, c.title, next)}
                        onRequestDelete={() => setDeleteTargetId(c.id)}
                      />
                    )
                  })}
            </div>

            {/* 已归档区：可折叠，展开后每项可取消归档 */}
            {!collapsed && archivedConversations.length > 0 && (
              <div className="border-t p-2">
                <button
                  type="button"
                  onClick={() => setShowArchived((v) => !v)}
                  className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-xs font-medium text-muted-foreground transition hover:bg-accent hover:text-foreground"
                >
                  {showArchived ? (
                    <ChevronDown className="size-3.5" />
                  ) : (
                    <ChevronRight className="size-3.5" />
                  )}
                  <Archive className="size-3.5" />
                  <span>已归档</span>
                  <span className="ml-auto tabular-nums">{archivedConversations.length}</span>
                </button>
                {showArchived && (
                  <div className="mt-1 space-y-1">
                    {archivedConversations.map((c) => {
                      const firstAgent = c.agentIds[0] ? agents[c.agentIds[0]] : null
                      return (
                        <ConversationItem
                          key={c.id}
                          conversation={c}
                          firstAgent={firstAgent}
                          isActive={activeId === c.id}
                          isRenaming={renamingId === c.id}
                          isArchived
                          onActivate={() => setActive(c.id)}
                          onTogglePin={() => void handleTogglePin(c.id)}
                          onToggleArchive={() => void handleToggleArchive(c.id)}
                          onStartRename={() => setRenamingId(c.id)}
                          onFinishRename={(next) => void finishRename(c.id, c.title, next)}
                          onRequestDelete={() => setDeleteTargetId(c.id)}
                        />
                      )
                    })}
                  </div>
                )}
              </div>
            )}
          </ScrollArea>
        </>
      ) : mode === 'artifacts' ? (
        !collapsed && <ArtifactLibrary />
      ) : mode === 'agents' ? (
        !collapsed && <AgentLibrary />
      ) : null}
      </div>

      {/* 底部工具栏（对齐 t3code SidebarChromeFooter：设置 / 分析 / 主题） */}
      <div
        className={cn(
          'flex shrink-0 items-center border-t border-sidebar-border/80',
          collapsed ? 'flex-col gap-1 px-1 py-2' : 'gap-1 px-2 py-2',
        )}
      >
        <Button
          size="icon-sm"
          variant="ghost"
          className="group text-muted-foreground hover:bg-sidebar-accent hover:text-sidebar-foreground"
          onClick={() => setSettingsOpen(true)}
          title="API 设置"
          aria-label="API 设置"
        >
          <SettingsIcon className="size-4 motion-safe:transition-transform motion-safe:duration-300 motion-safe:ease-out motion-safe:group-hover:rotate-45 motion-safe:group-active:scale-90" />
        </Button>
        <Button
          size="icon-sm"
          variant="ghost"
          className={cn(
            'text-muted-foreground hover:bg-sidebar-accent hover:text-sidebar-foreground',
            mode === 'analytics' && 'bg-sidebar-accent text-sidebar-accent-foreground',
          )}
          onClick={() => setMode(mode === 'analytics' ? 'conversations' : 'analytics')}
          title="用量分析"
          aria-label="用量分析"
        >
          <BarChart3 className="size-4" />
        </Button>
        <ThemeToggle />
      </div>

      {dialogOpen && <NewConversationDialog open={dialogOpen} onOpenChange={setDialogOpen} />}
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

function CollapsedItem({
  conv,
  firstAgent,
  isActive,
  onActivate,
}: {
  conv: ConversationRow
  firstAgent: AgentRow | null
  isActive: boolean
  onActivate: () => void
}) {
  const unread = useUnreadCount(conv.id)
  return (
    <button
      type="button"
      onClick={onActivate}
      title={conv.title}
      className={cn(
        'relative flex w-full justify-center rounded-md p-1.5 transition hover:bg-accent',
        isActive && 'bg-accent ring-2 ring-primary/50',
      )}
    >
      {firstAgent ? (
        <AgentAvatar agent={firstAgent} size="md" />
      ) : (
        <Avatar className="size-8">
          <AvatarFallback className="text-sm">?</AvatarFallback>
        </Avatar>
      )}
      {conv.pinnedAt && (
        <Pin className="absolute -right-0 -top-0 size-3 fill-amber-400 text-amber-500" />
      )}
      {unread > 0 && !isActive && (
        <span className="absolute -bottom-0.5 -right-0.5 inline-flex h-3.5 min-w-3.5 items-center justify-center rounded-full bg-red-500 px-1 text-[9px] font-medium leading-none text-white">
          {unread > 9 ? '9+' : unread}
        </span>
      )}
    </button>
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
  return (
    <div
      className={cn(
        'group flex w-full items-center gap-3 rounded-md px-2 py-2 transition hover:bg-accent',
        isActive && 'bg-accent',
        isPinned && 'bg-amber-50/40 dark:bg-amber-950/10',
      )}
    >
      <button
        type="button"
        onClick={onActivate}
        className="flex min-w-0 flex-1 items-center gap-3 text-left"
        disabled={isRenaming}
      >
        <div className="relative">
          {firstAgent ? (
            <AgentAvatar agent={firstAgent} size="lg" />
          ) : (
            <Avatar className="size-9 shrink-0">
              <AvatarFallback className="text-sm">?</AvatarFallback>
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
              <div className="truncate text-sm font-medium">{conversation.title}</div>
            </div>
          )}
          <div className="truncate text-xs text-muted-foreground">
            {conversation.mode === 'single' ? '单聊' : '群聊'} · {conversation.agentIds.length} 位 Agent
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
            {isPinned ? <PinOff className="size-4" /> : <Pin className="size-4" />}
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
            {isArchived ? <ArchiveRestore className="size-4" /> : <Archive className="size-4" />}
          </button>
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation()
              onStartRename()
            }}
            title="重命名"
            className="transition-colors hover:text-primary"
          >
            <Pencil className="size-4" />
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
            <Trash2 className="size-4" />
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
      className="w-full rounded border border-primary/40 bg-background px-1.5 py-0.5 text-sm font-medium outline-none ring-2 ring-primary/30"
    />
  )
}

function TabButton({
  mode,
  self,
  collapsed,
  onClick,
  icon,
  label,
}: {
  mode: Mode
  self: Mode
  collapsed: boolean
  onClick: () => void
  icon: React.ReactNode
  label: string
}) {
  const active = mode === self
  if (collapsed) {
    return (
      <button
        type="button"
        onClick={onClick}
        title={label}
        className={cn(
          'flex size-8 items-center justify-center rounded-lg transition',
          active
            ? 'bg-sidebar-accent text-sidebar-accent-foreground'
            : 'text-muted-foreground hover:bg-sidebar-accent/70 hover:text-sidebar-foreground',
        )}
      >
        {icon}
      </button>
    )
  }
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        'flex h-8 w-full items-center gap-2 rounded-lg px-2.5 text-[13px] font-medium transition',
        active
          ? 'bg-sidebar-accent text-sidebar-accent-foreground'
          : 'text-muted-foreground hover:bg-sidebar-accent/70 hover:text-sidebar-foreground',
      )}
    >
      {icon}
      {label}
    </button>
  )
}
