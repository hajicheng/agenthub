'use client'

import {
  AlertTriangle,
  ArrowLeft,
  ChevronRight,
  Download,
  FolderOpen,
  ListTree,
  MoreHorizontal,
  SlidersHorizontal,
  Trash2,
  UserPlus,
} from 'lucide-react'
import { useState } from 'react'

import { ConversationOutlineBody } from '@/components/conversation-outline'
import { RuntimePolicyDialog } from '@/components/RuntimeControls'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { UsageDetailsBody } from '@/components/usage-badge'
import type { ConversationWithMeta } from '@/db/schema'
import { clearConversationHistory as clearConversationHistoryAPI, fetchMessages } from '@/lib/api'
import { buildConversationExportMarkdown, downloadMarkdownFile } from '@/lib/conversation-export'
import {
  useAppStore,
  useConversationUsageTotal,
  useTopLevelRunningRuns,
  useUserMessagesForConversation,
} from '@/stores/app-store'

/** 顶栏「会话详情 / 更多」Popover：收纳用量、目录、文件库、添加 Agent、工具权限、导出与清空 */
export function ConversationDetailsPopover({
  conversation,
  onOpenFiles,
  onOpenAddAgent,
}: {
  conversation: ConversationWithMeta
  onOpenFiles: () => void
  onOpenAddAgent: () => void
}) {
  const [open, setOpen] = useState(false)
  const [view, setView] = useState<'overview' | 'outline'>('overview')
  const [policyOpen, setPolicyOpen] = useState(false)
  const [clearOpen, setClearOpen] = useState(false)
  const [clearing, setClearing] = useState(false)
  const [clearError, setClearError] = useState<string | null>(null)
  const [exporting, setExporting] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  const agents = useAppStore((s) => s.agents)
  const clearConversationHistory = useAppStore((s) => s.clearConversationHistory)
  const clearPendingAttachments = useAppStore((s) => s.clearPendingAttachments)
  const usage = useConversationUsageTotal(conversation.id)
  const userMessages = useUserMessagesForConversation(conversation.id)
  const runningRuns = useTopLevelRunningRuns(conversation.id)
  const isRunning = runningRuns.length > 0
  const starredCount = (conversation.bookmarkedMessageIds ?? []).filter(
    (id) => userMessages.some((m) => m.id === id),
  ).length

  const handleOpenChange = (next: boolean) => {
    setOpen(next)
    if (!next) {
      setView('overview')
      setActionError(null)
    }
  }

  const handleExport = async () => {
    if (exporting) return
    setExporting(true)
    setActionError(null)
    try {
      const messages = await fetchMessages(conversation.id)
      const markdown = buildConversationExportMarkdown({
        agents,
        conversation,
        conversationId: conversation.id,
        messages,
      })
      downloadMarkdownFile(conversation.title, markdown)
      setOpen(false)
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err))
    } finally {
      setExporting(false)
    }
  }

  const handleConfirmClear = async () => {
    if (clearing || isRunning) return
    setClearing(true)
    setClearError(null)
    try {
      const result = await clearConversationHistoryAPI(conversation.id)
      clearConversationHistory(conversation.id, result.conversation)
      clearPendingAttachments(conversation.id)
      setClearOpen(false)
    } catch (err) {
      setClearError(err instanceof Error ? err.message : String(err))
    } finally {
      setClearing(false)
    }
  }

  return (
    <>
      <Popover open={open} onOpenChange={handleOpenChange}>
        <PopoverTrigger
          render={
            <Button
              size="icon-sm"
              variant="ghost"
              aria-label="会话详情"
              title="会话详情与更多"
              className="size-8"
            />
          }
        >
          <MoreHorizontal className="size-4" />
        </PopoverTrigger>
        {open && (
          <PopoverContent
            align="end"
            className={view === 'outline' ? 'flex max-h-[70vh] w-[min(calc(100vw-2rem),22rem)] flex-col gap-0 overflow-hidden p-0' : 'max-h-[78vh] w-80 gap-0 overflow-y-auto p-2'}
          >
            {view === 'outline' ? (
              <>
                <div className="flex items-center gap-1 border-b px-2 py-1.5">
                  <Button
                    type="button"
                    size="xs"
                    variant="ghost"
                    onClick={() => setView('overview')}
                    className="gap-1 text-xs text-muted-foreground"
                  >
                    <ArrowLeft className="size-3.5" />
                    返回
                  </Button>
                </div>
                <ConversationOutlineBody conversationId={conversation.id} onAfterJump={() => setOpen(false)} />
              </>
            ) : (
              <div className="space-y-2">
                <div className="space-y-0.5">
                  <MenuRow
                    icon={<ListTree className="size-3.5" />}
                    label="对话目录"
                    meta={userMessages.length > 0 ? `${userMessages.length} 条${starredCount > 0 ? ` · ${starredCount} 收藏` : ''}` : '暂无'}
                    disabled={userMessages.length === 0}
                    chevron
                    onClick={() => setView('outline')}
                  />
                  <MenuRow
                    icon={<FolderOpen className="size-3.5" />}
                    label="会话文件库"
                    onClick={() => {
                      setOpen(false)
                      onOpenFiles()
                    }}
                  />
                  <MenuRow
                    icon={<UserPlus className="size-3.5" />}
                    label="添加 Agent"
                    onClick={() => {
                      setOpen(false)
                      onOpenAddAgent()
                    }}
                  />
                  <MenuRow
                    icon={<SlidersHorizontal className="size-3.5" />}
                    label="工具权限与预算"
                    onClick={() => {
                      setOpen(false)
                      setPolicyOpen(true)
                    }}
                  />
                </div>

                <div className="border-t border-border/60 pt-1.5">
                  <MenuRow
                    icon={<Download className="size-3.5" />}
                    label={exporting ? '正在导出…' : '导出会话 Markdown'}
                    disabled={exporting}
                    onClick={() => void handleExport()}
                  />
                  <MenuRow
                    icon={<Trash2 className="size-3.5 text-destructive" />}
                    label="清空历史消息"
                    disabled={isRunning}
                    danger
                    onClick={() => {
                      setOpen(false)
                      setClearError(null)
                      setClearOpen(true)
                    }}
                  />
                </div>

                {actionError && <p role="alert" className="px-2 text-xs text-destructive">{actionError}</p>}

                {usage.runCount > 0 && (
                  <div className="border-t border-border/60 px-1.5 pt-2.5">
                    <UsageDetailsBody conversationId={conversation.id} />
                  </div>
                )}
              </div>
            )}
          </PopoverContent>
        )}
      </Popover>

      {policyOpen && (
        <RuntimePolicyDialog
          key={`${conversation.id}-${conversation.runTokenBudget ?? ''}`}
          conversation={conversation}
          open={policyOpen}
          onOpenChange={setPolicyOpen}
        />
      )}

      {clearOpen && (
        <Dialog
          open={clearOpen}
          onOpenChange={(next) => {
            if (!clearing) {
              setClearOpen(next)
              if (!next) setClearError(null)
            }
          }}
        >
          <DialogContent>
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <AlertTriangle className="size-4 text-destructive" />
                清空会话历史？
              </DialogTitle>
              <DialogDescription>
                将删除当前会话的所有历史消息、运行记录和上下文压缩摘要，无法撤销。产物、附件和
                workspace 文件不会被删除。
              </DialogDescription>
            </DialogHeader>
            {clearError && <p role="alert" className="text-xs text-destructive">{clearError}</p>}
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                disabled={clearing}
                onClick={() => {
                  setClearError(null)
                  setClearOpen(false)
                }}
              >
                取消
              </Button>
              <Button type="button" variant="destructive" disabled={clearing || isRunning} onClick={() => void handleConfirmClear()}>
                {clearing ? '清空中...' : '清空历史'}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </>
  )
}

function MenuRow({
  icon,
  label,
  meta,
  disabled,
  chevron,
  danger,
  onClick,
}: {
  icon: React.ReactNode
  label: string
  meta?: string
  disabled?: boolean
  chevron?: boolean
  danger?: boolean
  onClick: () => void
}) {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onClick}
      className={`flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs transition-colors hover:bg-accent disabled:cursor-not-allowed disabled:opacity-45 ${
        danger ? 'text-destructive hover:text-destructive' : 'text-foreground'
      }`}
    >
      <span className="shrink-0 text-muted-foreground">{icon}</span>
      <span className="min-w-0 flex-1 truncate">{label}</span>
      {meta && <span className="shrink-0 text-[11px] text-muted-foreground">{meta}</span>}
      {chevron && <ChevronRight className="size-3.5 shrink-0 text-muted-foreground/70" />}
    </button>
  )
}
