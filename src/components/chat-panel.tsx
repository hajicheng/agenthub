'use client'

import { BotGroupSettingsDialog, GroupAvatar } from '@/components/bots/bot-group'
import { BotAvatar } from '@/components/bots/bot-avatar'
import { BotSettingsDialog } from '@/components/bots/bot-settings-dialog'

import {
  FilePenLine,
  FolderGit2,
  FolderTree,
  Layers,
  Menu,
  MessagesSquare,
  PanelLeftOpen,
  Plus,
  Settings2,
  X,
} from 'lucide-react'
import dynamic from 'next/dynamic'
import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'

import { AgentInfoPopover } from '@/components/agent-info-popover'
import { BackgroundTasksDrawer } from '@/components/background-tasks-drawer'
import { ConversationDetailsPopover } from '@/components/chat/header/ConversationDetailsPopover'
import { EmptyConversationHeroHeader, EmptyConversationPrompts } from '@/components/chat/timeline/EmptyConversationHero'
import { MessageInput } from '@/components/message-input'
import { MessageList } from '@/components/message-list'
import { diffTabPendingId, isDiffTabId } from '@/components/pending-writes-panel'
import { PinnedMessagesBar } from '@/components/pinned-messages-bar'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { ConversationWorkflow } from '@/components/workflow/conversation-workflow'
import type { AgentRow } from '@/db/schema'
import { fetchPendingDispatchPlans, fetchRuntimeSnapshot, renameConversation } from '@/lib/api'
import { cn } from '@/lib/utils'
import {
  useActiveConversation,
  useActiveTab,
  useAppStore,
  useOpenFiles,
  usePendingWrites,
} from '@/stores/app-store'

const AddAgentDialog = dynamic(
  () => import('@/components/add-agent-dialog').then((m) => m.AddAgentDialog),
  { ssr: false },
)
const ArtifactLibrary = dynamic(
  () => import('@/components/artifact-library').then((m) => m.ArtifactLibrary),
  { ssr: false },
)
const FileLibraryDialog = dynamic(
  () => import('@/components/file-library-dialog').then((m) => m.FileLibraryDialog),
  { ssr: false },
)
const FileTab = dynamic(
  () => import('@/components/file-tab').then((m) => m.FileTab),
  { ssr: false },
)
const PendingWriteDiffTab = dynamic(
  () => import('@/components/pending-write-diff-tab').then((m) => m.PendingWriteDiffTab),
  { ssr: false },
)

function workspaceDirName(boundPath: string): string {
  const parts = boundPath.replace(/[/\\]+$/, '').split(/[/\\]/)
  return parts[parts.length - 1] || boundPath
}

export function ChatPanel() {
  const conv = useActiveConversation()
  const agents = useAppStore((s) => s.agents)
  const streamConnected = useAppStore((s) => s.streamConnected)
  const fileExplorerOpen = useAppStore((s) => s.fileExplorerOpen)
  const previewArtifactId = useAppStore((s) => s.previewArtifactId)
  const setFileExplorerOpen = useAppStore((s) => s.setFileExplorerOpen)
  const closeFile = useAppStore((s) => s.closeFile)
  const setActiveTab = useAppStore((s) => s.setActiveTab)
  const setMobileSidebarOpen = useAppStore((s) => s.setMobileSidebarOpen)
  const botsTab = useAppStore(s => s.sidebarMode === 'bots')
  const sidebarCollapsed = useAppStore((s) => s.sidebarCollapsed)
  const setSidebarCollapsed = useAppStore((s) => s.setSidebarCollapsed)
  const upsertConversation = useAppStore((s) => s.upsertConversation)
  const setPendingDispatchPlansForConversation = useAppStore(
    (s) => s.setPendingDispatchPlansForConversation,
  )
  const [addOpen, setAddOpen] = useState(false)
  const [filesOpen, setFilesOpen] = useState(false)
  const [artifactsOpen, setArtifactsOpen] = useState(false)
  const [botSettingsOpen, setBotSettingsOpen] = useState(false)
  const [groupSettingsOpen, setGroupSettingsOpen] = useState(false)
  const [binding, setBinding] = useState<{ id: string; name: string }>()
  const activeBot = useAppStore((s) => (conv?.botId ? s.bots[conv.botId] : null))
  const conversationId = conv?.id
  const setRuntimeSnapshot = useAppStore((s) => s.setRuntimeSnapshot)

  const artifactCount = useAppStore((s) => {
    if (!conversationId) return 0
    let count = 0
    for (const artifact of Object.values(s.artifacts)) {
      if (artifact.conversationId === conversationId) count++
    }
    return count
  })
  const conversationMessageIds = useAppStore((s) => (conversationId ? s.messageIdsByConv[conversationId] : undefined))
  const isConfirmedEmpty = conversationMessageIds !== undefined && conversationMessageIds.length === 0

  const openFiles = useOpenFiles(conv?.id ?? '')
  const activeTab = useActiveTab(conv?.id ?? '')
  const showingChat = activeTab === 'chat' || !openFiles.includes(activeTab)
  const chatBody = useRef<HTMLDivElement>(null)
  const composerStack = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const body = chatBody.current
    const stack = composerStack.current
    if (!body || !stack) return
    const measure = () => body.style.setProperty('--composer-inset', stack.offsetHeight + 'px')
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(stack, { box: 'border-box' })
    return () => observer.disconnect()
  }, [conversationId, showingChat])

  const pendingWrites = usePendingWrites(conv?.id ?? null)
  const pendingById = useMemo(
    () => new Map(pendingWrites.map((p) => [p.id, p])),
    [pendingWrites],
  )

  useEffect(() => {
    if (!conv) return
    for (const tabId of openFiles) {
      if (isDiffTabId(tabId) && !pendingById.has(diffTabPendingId(tabId))) {
        closeFile(conv.id, tabId)
      }
    }
  }, [conv, openFiles, pendingById, closeFile])

  useEffect(() => {
    if (!conv) return
    let cancelled = false
    fetchPendingDispatchPlans(conv.id)
      .then((list) => {
        if (!cancelled) setPendingDispatchPlansForConversation(conv.id, list.filter((plan) => !plan.unified))
      })
      .catch((err) => {
        console.warn('[ChatPanel] fetch pending dispatch plans failed', err)
      })
    return () => {
      cancelled = true
    }
  }, [conv, setPendingDispatchPlansForConversation])

  useEffect(() => {
    if (!conversationId) return
    let active = true
    fetchRuntimeSnapshot(conversationId)
      .then((snapshot) => { if (active) setRuntimeSnapshot(conversationId, snapshot) })
      .catch((err: Error) => console.warn('[ChatPanel] runtime snapshot failed', err))
    return () => { active = false }
  }, [conversationId, setRuntimeSnapshot])

  if (!conv) {
    return (
      <main className="flex min-w-0 flex-1 flex-col bg-sidebar">
        <div className="drag-region flex h-[var(--workspace-topbar-height)] shrink-0 items-center px-3">
          {sidebarCollapsed && (
            <Button
              size="icon-sm"
              variant="ghost"
              className="no-drag group hidden text-muted-foreground hover:bg-sidebar-accent hover:text-sidebar-foreground md:inline-flex"
              onClick={() => setSidebarCollapsed(false)}
              aria-label="展开侧边栏"
              title="展开"
            >
              <span className="inline-flex motion-safe:transition-transform motion-safe:duration-200 motion-safe:ease-out motion-safe:group-hover:translate-x-0.5 motion-safe:group-active:scale-90">
                <PanelLeftOpen className="size-4" />
              </span>
            </Button>
          )}
        </div>
        <div
          className={cn(
            'flex min-h-0 flex-1 items-center justify-center bg-background md:mb-2 md:mr-2 md:border-y md:border-r md:border-border/80',
            sidebarCollapsed ? 'md:rounded-xl md:border-l' : 'md:rounded-r-xl',
          )}
        >
          <div className="flex max-w-sm flex-col items-center gap-4 px-6 text-center">
            <div className="flex size-12 items-center justify-center rounded-xl border border-border bg-card">
              <MessagesSquare className="size-5 text-muted-foreground" />
            </div>
            <div className="space-y-1.5">
              <h2 className="text-base font-semibold tracking-tight">{botsTab ? '选择一个 Bot 或群聊' : '开始你的多 Agent 协作'}</h2>
              <p className="text-xs leading-5 text-muted-foreground">
                {botsTab ? '点击左侧加号创建 Bot。拥有两位 Bot 后就可以发起群聊。'
                  : '从左侧选择一个会话继续聊天，或点击「+ 新建对话」选择一个或多个 Agent 开始'}
              </p>
            </div>
          </div>
        </div>
      </main>
    )
  }

  const participantAgents = conv.agentIds.map((id) => agents[id]).filter(Boolean)

  return (
    <main className="relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-sidebar">
      <header
        className={cn(
          'drag-region flex h-[var(--workspace-topbar-height)] shrink-0 items-center gap-3 overflow-hidden bg-sidebar pr-36',
          sidebarCollapsed ? 'pl-3' : 'pl-4',
        )}
      >
        <div className="no-drag flex min-w-0 flex-1 items-center gap-2 overflow-hidden">
          {sidebarCollapsed && (
            <Button
              size="icon-sm"
              variant="ghost"
              className="group hidden size-8 shrink-0 text-muted-foreground hover:bg-sidebar-accent hover:text-sidebar-foreground md:inline-flex"
              onClick={() => setSidebarCollapsed(false)}
              aria-label="展开侧边栏"
              title="展开"
            >
              <span className="inline-flex motion-safe:transition-transform motion-safe:duration-200 motion-safe:ease-out motion-safe:group-hover:translate-x-0.5 motion-safe:group-active:scale-90">
                <PanelLeftOpen className="size-4" />
              </span>
            </Button>
          )}
          <Button
            size="icon-sm"
            variant="ghost"
            onClick={() => setMobileSidebarOpen(true)}
            title="打开会话列表"
            className="size-8 md:hidden"
          >
            <Menu className="size-4" />
          </Button>
          {conv.botGroup ? <GroupAvatar group={conv.botGroup} /> : conv.isBot && <BotAvatar avatar={activeBot?.avatar ?? conv.botProfile?.avatar} className="size-8 rounded-xl" />}
          {!conv.isBot && <ParticipantStack
            agents={participantAgents}
            showAdd={conv.mode === 'group'}
            onAdd={() => setAddOpen(true)}
          />}
          <EditableTitle
            key={conv.id}
            title={conv.title}
            subtitle={
              conv.botGroup
                ? `群聊 · ${conv.botGroup.members.map((m) => m.name).join('、')} · ${conv.botGroup.members.find((m) => m.id === conv.botGroup?.defaultBotId)?.name ?? '全员'}默认回复`
                : activeBot
                  ? `Bot · ${activeBot.name}${conv.isPrimaryBotChat ? '（主聊天）' : '（附加聊天）'} · 双击重命名聊天`
                  : `${conv.isBot ? 'Bot' : conv.mode === 'single' ? '单聊' : '群聊'} · ${participantAgents.length} 位 Agent · 双击重命名`
            }
            onRename={async (nextTitle) => {
              const updated = await renameConversation(conv.id, nextTitle)
              upsertConversation(updated)
            }}
          />
          {conv.workspaceMode === 'local' && conv.workspaceBoundPath && (
            <span
              title={`本地工作目录：${conv.workspaceBoundPath}`}
              className="hidden shrink-0 items-center gap-1 rounded-full border border-border/80 bg-muted/60 px-2 py-0.5 text-[11px] text-muted-foreground sm:inline-flex"
            >
              <FolderGit2 className="size-3 shrink-0" />
              <span className="max-w-28 truncate font-mono">local · {workspaceDirName(conv.workspaceBoundPath)}</span>
            </span>
          )}
        </div>

        <div className="no-drag flex shrink-0 items-center gap-1.5">
          {activeBot && (
            <Button
              size="xs"
              variant="outline"
              onClick={() => setBotSettingsOpen(true)}
              className="h-8 gap-1 rounded-lg px-2 text-xs"
              title="管理 Bot 身份、长期记忆与执行配置"
            >
              <Settings2 className="size-3.5" />
              <span className="hidden sm:inline">Bot 设置</span>
            </Button>
          )}
          {conv.botGroup && (
            <Button
              size="xs"
              variant="outline"
              onClick={() => setGroupSettingsOpen(true)}
              className="h-8 gap-1 rounded-lg px-2 text-xs"
              title="管理群聊默认回复者与成员长期记忆授权"
            >
              <Settings2 className="size-3.5" />
              <span className="hidden sm:inline">群聊设置</span>
            </Button>
          )}
          <BackgroundTasksDrawer key={`background-${conv.id}`} conversationId={conv.id} />

          {/* 右侧工作面板切换组（文件树 / 产物库） */}
          <div className="flex h-8 items-center rounded-lg border border-border/70 bg-muted/40 p-0.5">
            <Button
              size="icon-xs"
              variant={fileExplorerOpen ? 'secondary' : 'ghost'}
              onClick={() => setFileExplorerOpen(!fileExplorerOpen)}
              title={fileExplorerOpen ? '关闭文件树' : '打开文件树'}
              className="size-7 rounded-md"
            >
              <FolderTree className="size-3.5" />
            </Button>
            <Button
              size="xs"
              variant={artifactsOpen || previewArtifactId ? 'secondary' : 'ghost'}
              onClick={() => setArtifactsOpen(true)}
              title="本会话产物库"
              className="h-7 gap-1 rounded-md px-1.5"
            >
              <Layers className="size-3.5" />
              {artifactCount > 0 && (
                <span className="font-mono text-[10px] tabular-nums text-muted-foreground">
                  {artifactCount}
                </span>
              )}
            </Button>
          </div>

          <ConversationWorkflow key={`workflow:${conv.id}`} conversation={conv} onBinding={setBinding} />

          <ConversationDetailsPopover
            key={`details:${conv.id}`}
            conversation={conv}
            onOpenFiles={() => setFilesOpen(true)}
            onOpenAddAgent={() => setAddOpen(true)}
          />

          <span
            className="inline-flex h-8 shrink-0 items-center gap-1.5 px-1.5 text-[11px] text-muted-foreground"
            title={streamConnected ? '实时事件流已连接' : '连接已断开，正在重连'}
          >
            <span
              className={cn(
                'size-1.5 rounded-full',
                streamConnected ? 'bg-emerald-500' : 'animate-pulse bg-amber-500',
              )}
            />
            <span>{streamConnected ? '已连接' : '重连中'}</span>
          </span>
        </div>
      </header>
      {botSettingsOpen && activeBot && (
        <BotSettingsDialog botId={activeBot.id} onOpenChange={setBotSettingsOpen} />
      )}
      {groupSettingsOpen && conv.botGroup && (
        <BotGroupSettingsDialog conversation={conv} onOpenChange={setGroupSettingsOpen} />
      )}

      <div
        className={cn(
          'flex min-h-0 flex-1 flex-col overflow-hidden bg-background md:mb-2 md:mr-2 md:border-y md:border-r md:border-border/80',
          sidebarCollapsed ? 'md:rounded-xl md:border-l' : 'md:rounded-r-xl',
        )}
      >
        {openFiles.length > 0 && (
          <div className="flex shrink-0 items-center gap-1 overflow-x-auto border-b bg-card/50 px-2 py-1 text-xs">
            <TabButton
              label="对话"
              active={activeTab === 'chat'}
              onClick={() => setActiveTab(conv.id, 'chat')}
            />
            {openFiles.map((tabId) => {
              if (isDiffTabId(tabId)) {
                const pw = pendingById.get(diffTabPendingId(tabId))
                const name = pw ? pw.path.split('/').pop() ?? pw.path : '已处理'
                return (
                  <TabButton
                    key={tabId}
                    label={`diff: ${name}`}
                    tooltip={pw?.path}
                    icon={<FilePenLine className="size-3 text-primary" />}
                    active={activeTab === tabId}
                    onClick={() => setActiveTab(conv.id, tabId)}
                    onClose={() => closeFile(conv.id, tabId)}
                    highlight
                  />
                )
              }
              return (
                <TabButton
                  key={tabId}
                  label={tabId.split('/').pop() ?? tabId}
                  tooltip={tabId}
                  active={activeTab === tabId}
                  onClick={() => setActiveTab(conv.id, tabId)}
                  onClose={() => closeFile(conv.id, tabId)}
                />
              )
            })}
          </div>
        )}

        {showingChat ? (
          <>
            <div className="chat-content-lane"><PinnedMessagesBar conversationId={conv.id} /></div>
            <div
              ref={chatBody}
              data-chat-body
              className={cn(
                'relative flex min-h-0 flex-1 flex-col',
                isConfirmedEmpty && 'gap-5 overflow-y-auto py-8',
              )}
            >
              <MessageList conversationId={conv.id} hideEmptyPlaceholder />
              {isConfirmedEmpty && (conv.isBot ? (
                <div className="mx-auto mt-auto flex max-w-lg flex-col items-center gap-3 px-6 text-center">
                  {conv.botGroup ? <div className="flex flex-wrap justify-center gap-3">
                    {conv.botGroup.members.map(m => <div key={m.id} className="grid justify-items-center gap-1 text-xs">
                      <BotAvatar avatar={m.avatar} className="size-12" />{m.name}
                    </div>)}
                  </div> : <BotAvatar avatar={conv.botProfile?.avatar} className="size-16 rounded-2xl" />}
                  <h2 className="text-xl font-semibold break-all">{!conv.botGroup && '你好，我是'}{conv.title}</h2>
                  <p className="line-clamp-4 whitespace-pre-wrap text-sm text-muted-foreground">
                    {conv.botGroup ? '输入 @ 选择回复成员，@everyone 让全员回复。' : conv.botProfile?.purpose || '今天想让我帮你做点什么？'}
                  </p>
                </div>
              ) : <EmptyConversationHeroHeader conversationId={conv.id} className="mt-auto" />)}
              <div
                ref={composerStack}
                data-composer-stack
                className={cn(
                  'chat-content-lane z-10',
                  isConfirmedEmpty ? 'relative w-full' : 'absolute inset-x-0 bottom-0 pb-3',
                )}
              >
                <MessageInput
                  key={conv.id}
                  conversationId={conv.id}
                  workflowName={binding && binding.id === conv.workflowId ? binding.name : undefined}
                />
              </div>
              {isConfirmedEmpty && <EmptyConversationPrompts conversationId={conv.id} className="mb-auto" />}
            </div>
          </>
        ) : isDiffTabId(activeTab) ? (
          <PendingWriteDiffTab conversationId={conv.id} pendingId={diffTabPendingId(activeTab)} />
        ) : (
          <FileTab conversationId={conv.id} relPath={activeTab} />
        )}
      </div>

      {addOpen && (
        <AddAgentDialog
          open={addOpen}
          onOpenChange={setAddOpen}
          conversationId={conv.id}
          existingAgentIds={conv.agentIds}
        />
      )}

      {filesOpen && (
        <FileLibraryDialog
          open={filesOpen}
          onOpenChange={setFilesOpen}
          conversationId={conv.id}
        />
      )}

      {artifactsOpen && (
        <Dialog open={artifactsOpen} onOpenChange={setArtifactsOpen}>
          <DialogContent className="grid max-h-[min(680px,calc(100vh-2rem))] max-w-md grid-rows-[auto_minmax(0,1fr)] overflow-hidden p-0">
            <DialogHeader className="border-b px-4 py-3">
              <DialogTitle className="flex items-center gap-2 text-sm">
                <Layers className="size-4 text-muted-foreground" />
                会话产物
              </DialogTitle>
              <DialogDescription className="truncate text-xs" title={conv.title}>
                {conv.title}
              </DialogDescription>
            </DialogHeader>
            <ArtifactLibrary conversationId={conv.id} showConversationTitle={false} />
          </DialogContent>
        </Dialog>
      )}
    </main>
  )
}

function EditableTitle({
  title,
  subtitle,
  onRename,
}: {
  title: string
  subtitle: string
  onRename: (nextTitle: string) => Promise<void>
}) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(title)
  const [saving, setSaving] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)

  const startEditing = () => {
    setDraft(title)
    setEditing(true)
    requestAnimationFrame(() => {
      inputRef.current?.focus()
      inputRef.current?.select()
    })
  }

  const commit = async () => {
    if (saving) return
    const trimmed = draft.trim()
    setEditing(false)
    if (!trimmed || trimmed === title) return
    setSaving(true)
    try {
      await onRename(trimmed)
    } catch (err) {
      console.warn('[ChatPanel] rename failed', err)
    } finally {
      setSaving(false)
    }
  }

  if (editing) {
    return (
      <input
        ref={inputRef}
        value={draft}
        maxLength={120}
        aria-label="编辑会话标题"
        onChange={(e) => setDraft(e.target.value)}
        onBlur={() => void commit()}
        onKeyDown={(e) => {
          if (e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) return
          if (e.key === 'Enter') {
            e.preventDefault()
            void commit()
          } else if (e.key === 'Escape') {
            e.preventDefault()
            setEditing(false)
          }
        }}
        className="h-7 min-w-0 flex-1 rounded-md border border-ring bg-background px-2 text-sm font-medium outline-none"
      />
    )
  }

  return (
    <button
      type="button"
      onDoubleClick={startEditing}
      title={subtitle}
      className="min-w-0 truncate rounded px-1 py-0.5 text-left text-sm font-medium transition-colors hover:bg-sidebar-accent/70"
    >
      {title}
    </button>
  )
}

const ParticipantStack = memo(function ParticipantStack({
  agents,
  showAdd,
  onAdd,
}: {
  agents: AgentRow[]
  showAdd?: boolean
  onAdd?: () => void
}) {
  const visibleAgents = agents.slice(0, 3)
  const hiddenAgents = agents.slice(3)
  const title = agents.map((agent) => agent.name).join(' / ')

  return (
    <div className="flex shrink-0 items-center gap-1" title={title}>
      <div className="flex shrink-0 -space-x-1.5 overflow-hidden">
        {visibleAgents.map((agent) => (
          <AgentInfoPopover
            key={agent.id}
            agent={agent}
            size="xs"
            avatarClassName="size-6 border-2 border-sidebar"
          />
        ))}
        {hiddenAgents.length > 0 && (
          <div
            className="flex size-6 shrink-0 items-center justify-center rounded-full border-2 border-sidebar bg-muted text-[10px] font-semibold text-muted-foreground"
            title={hiddenAgents.map((agent) => agent.name).join(' / ')}
          >
            +{hiddenAgents.length}
          </div>
        )}
      </div>
      {showAdd && onAdd && (
        <button
          type="button"
          onClick={onAdd}
          title="添加 Agent"
          aria-label="添加 Agent"
          className="inline-flex size-6 shrink-0 items-center justify-center rounded-full border border-dashed border-border text-muted-foreground transition-colors hover:border-foreground/40 hover:bg-sidebar-accent hover:text-foreground"
        >
          <Plus className="size-3" />
        </button>
      )}
    </div>
  )
})

function TabButton({
  label,
  tooltip,
  icon,
  active,
  highlight,
  onClick,
  onClose,
}: {
  label: string
  tooltip?: string
  icon?: React.ReactNode
  active: boolean
  highlight?: boolean
  onClick: () => void
  onClose?: () => void
}) {
  return (
    <div
      title={tooltip}
      className={cn(
        'group flex shrink-0 items-center gap-1.5 rounded-md border px-2.5 py-1 transition',
        active
          ? highlight
            ? 'border-primary/40 bg-primary/5 text-foreground shadow-sm'
            : 'border-primary/30 bg-background shadow-sm'
          : 'border-transparent text-muted-foreground hover:bg-accent hover:text-foreground',
      )}
    >
      {icon}
      <button type="button" onClick={onClick} className="max-w-[180px] truncate">
        {label}
      </button>
      {onClose && (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation()
            onClose()
          }}
          className="rounded p-0.5 opacity-50 transition hover:bg-accent hover:opacity-100"
          title="关闭"
        >
          <X className="size-3" />
        </button>
      )}
    </div>
  )
}
