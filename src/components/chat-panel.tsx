'use client'

import { AlertTriangle, FilePenLine, FolderOpen, FolderTree, Layers, Menu, MessagesSquare, PanelLeftOpen, UserPlus, X } from 'lucide-react'
import dynamic from 'next/dynamic'
import { memo, useEffect, useMemo, useState } from 'react'

import { AgentInfoPopover } from '@/components/agent-info-popover'
import { AskUserQuestionDialog } from '@/components/ask-user-question-dialog'
import { ConversationOutline } from '@/components/conversation-outline'
import { ConversationWorkflow } from '@/components/workflow/conversation-workflow'
import { PendingBashCommandsPanel } from '@/components/pending-bash-commands-panel'
import { PendingWritesPanel, diffTabPendingId, isDiffTabId } from '@/components/pending-writes-panel'
import { PinnedMessagesBar } from '@/components/pinned-messages-bar'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { MessageInput } from '@/components/message-input'
import { MessageList } from '@/components/message-list'
import { BackgroundTasksDrawer } from '@/components/background-tasks-drawer'
import { RuntimeNotices, RuntimePolicyControls } from '@/components/RuntimeControls'
import { UsageBadge } from '@/components/usage-badge'
import type { AgentRow } from '@/db/schema'
import { fetchPendingDispatchPlans, fetchRuntimeSnapshot } from '@/lib/api'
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
  const sidebarCollapsed = useAppStore((s) => s.sidebarCollapsed)
  const setSidebarCollapsed = useAppStore((s) => s.setSidebarCollapsed)
  const setPendingDispatchPlansForConversation = useAppStore(
    (s) => s.setPendingDispatchPlansForConversation,
  )
  const [addOpen, setAddOpen] = useState(false)
  const [filesOpen, setFilesOpen] = useState(false)
  const [artifactsOpen, setArtifactsOpen] = useState(false)
  const [binding, setBinding] = useState<{ id: string; name: string }>()
  const conversationId = conv?.id
  const setRuntimeSnapshot = useAppStore((s) => s.setRuntimeSnapshot)

  const openFiles = useOpenFiles(conv?.id ?? '')
  const activeTab = useActiveTab(conv?.id ?? '')
  const pendingWrites = usePendingWrites(conv?.id ?? null)
  const pendingById = useMemo(
    () => new Map(pendingWrites.map((p) => [p.id, p])),
    [pendingWrites],
  )

  // Pending 被 resolve（其他客户端 / SSE 移除）后，关闭对应的 diff tab —— 即使该 tab 当前在后台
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
              <h2 className="text-base font-semibold tracking-tight">开始你的多 Agent 协作</h2>
              <p className="text-xs leading-5 text-muted-foreground">
                从左侧选择一个会话继续聊天，或点击「+ 新建对话」选择一个或多个 Agent 开始
              </p>
            </div>
          </div>
        </div>
      </main>
    )
  }

  const participantAgents = conv.agentIds.map((id) => agents[id]).filter(Boolean)

  return (
    <main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-sidebar">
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
              className="group hidden shrink-0 text-muted-foreground hover:bg-sidebar-accent hover:text-sidebar-foreground md:inline-flex"
              onClick={() => setSidebarCollapsed(false)}
              aria-label="展开侧边栏"
              title="展开"
            >
              <span className="inline-flex motion-safe:transition-transform motion-safe:duration-200 motion-safe:ease-out motion-safe:group-hover:translate-x-0.5 motion-safe:group-active:scale-90">
                <PanelLeftOpen className="size-4" />
              </span>
            </Button>
          )}
          {/* 移动端汉堡按钮：打开 sidebar 抽屉 */}
          <Button
            size="icon-sm"
            variant="ghost"
            onClick={() => setMobileSidebarOpen(true)}
            title="打开会话列表"
            className="md:hidden"
          >
            <Menu className="size-4" />
          </Button>
          <ParticipantStack agents={participantAgents} />
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-1.5">
              <span className="min-w-0 truncate text-sm font-medium">{conv.title}</span>
              {conv.workspaceMode === 'local' && conv.workspaceBoundPath && (
                <span
                  title={`本地工作目录：${conv.workspaceBoundPath}`}
                  className="inline-flex shrink-0 items-center gap-1 rounded border border-amber-300 bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-800 dark:border-amber-900/50 dark:bg-amber-950/40 dark:text-amber-300"
                >
                  <AlertTriangle className="size-2.5" />
                  本地
                </span>
              )}
            </div>
            <div className="truncate text-xs text-muted-foreground">
              {conv.mode === 'single' ? '单聊' : '群聊'} · {participantAgents.length} 位 Agent
            </div>
          </div>
        </div>
        <div className="no-drag flex min-w-0 max-w-[65%] shrink-0 items-center gap-1 overflow-x-auto overscroll-contain [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
          <BackgroundTasksDrawer key={`background-${conv.id}`} conversationId={conv.id} />
          <RuntimePolicyControls key={conv.id} conversation={conv} />
          {/* 右侧面板切换（文件树 / 产物预览，互斥）。点同一个再关掉。 */}
          <Button
            size="icon-sm"
            variant={fileExplorerOpen ? 'default' : 'ghost'}
            onClick={() => setFileExplorerOpen(!fileExplorerOpen)}
            title={fileExplorerOpen ? '关闭文件树' : '打开文件树'}
          >
            <FolderTree className="size-4" />
          </Button>
          <Button
            size="icon-sm"
            variant={artifactsOpen || previewArtifactId ? 'default' : 'ghost'}
            onClick={() => setArtifactsOpen(true)}
            title="本会话产物库"
          >
            <Layers className="size-4" />
          </Button>
          <Button
            size="icon-sm"
            variant="ghost"
            onClick={() => setFilesOpen(true)}
            title="会话文件库"
          >
            <FolderOpen className="size-4" />
          </Button>
          <ConversationOutline conversationId={conv.id} />
          <ConversationWorkflow key={`workflow:${conv.id}`} conversation={conv} onBinding={setBinding} />
          <Button
            size="icon-sm"
            variant="ghost"
            onClick={() => setAddOpen(true)}
            title="添加 Agent"
          >
            <UserPlus className="size-4" />
          </Button>
          <UsageBadge conversationId={conv.id} />
          <Badge variant={streamConnected ? 'default' : 'outline'} className="gap-1 px-1.5 text-[11px]">
            <span
              className={`size-1.5 rounded-full ${streamConnected ? 'bg-green-500' : 'bg-zinc-400'}`}
            />
            {streamConnected ? '已连接' : '断开'}
          </Badge>
        </div>
      </header>

      <div
        className={cn(
          'flex min-h-0 flex-1 flex-col overflow-hidden bg-background md:mb-2 md:mr-2 md:border-y md:border-r md:border-border/80',
          sidebarCollapsed ? 'md:rounded-xl md:border-l' : 'md:rounded-r-xl',
        )}
      >
      {/* Tab bar：仅在有打开的文件 / diff 时显示（避免单 chat tab 时浪费空间） */}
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
                  icon={<FilePenLine className="size-3 text-[#3370FF]" />}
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

      {/* 主体：chat / file tab / pending diff tab */}
      {activeTab === 'chat' || !openFiles.includes(activeTab) ? (
        <>
          <PinnedMessagesBar conversationId={conv.id} />
          <MessageList conversationId={conv.id} />
          <PendingBashCommandsPanel conversationId={conv.id} />
          <PendingWritesPanel conversationId={conv.id} />
          <RuntimeNotices conversationId={conv.id} />
          <MessageInput conversationId={conv.id} workflowName={binding && binding.id === conv.workflowId ? binding.name : undefined} />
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

      <AskUserQuestionDialog conversationId={conv.id} />
    </main>
  )
}

const ParticipantStack = memo(function ParticipantStack({ agents }: { agents: AgentRow[] }) {
  const visibleAgents = agents.slice(0, 3)
  const hiddenAgents = agents.slice(3)
  const title = agents.map((agent) => agent.name).join(' / ')

  return (
    <div className="flex shrink-0 -space-x-2 overflow-hidden pr-1" title={title}>
      {visibleAgents.map((agent) => (
        <AgentInfoPopover
          key={agent.id}
          agent={agent}
          size="sm"
          avatarClassName="border-2 border-background"
        />
      ))}
      {hiddenAgents.length > 0 && (
        <div
          className="flex size-7 shrink-0 items-center justify-center rounded-full border-2 border-background bg-muted text-[11px] font-semibold text-muted-foreground"
          title={hiddenAgents.map((agent) => agent.name).join(' / ')}
        >
          +{hiddenAgents.length}
        </div>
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
            ? 'border-[#3370FF]/40 bg-[#3370FF]/5 text-foreground shadow-sm'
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
