'use client'

import { AlertTriangle, FolderSearch } from 'lucide-react'
import { useEffect, useState } from 'react'

import { AgentAvatar } from '@/components/agent-avatar'
import { DirPickerDialog } from '@/components/dir-picker-dialog'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { WorkflowPreview } from '@/components/workflow/workflow-preview'
import { createConversation, getServerPlatform, type ServerPlatform } from '@/lib/api'
import { cn } from '@/lib/utils'
import type { WorkflowDocument } from '@/lib/workflow-model'
import { fetchWorkflowProviders, listWorkflows, type WorkflowExternalAgent } from '@/lib/ws/workflow-ws-service'
import { useAgentList, useAppStore } from '@/stores/app-store'
import { useWorkflowStore } from '@/stores/workflow-store'

type WorkspaceMode = 'sandbox' | 'local'

export function NewConversationDialog({
  open,
  onOpenChange,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const agents = useAgentList()
  const upsertConversation = useAppStore((s) => s.upsertConversation)
  const setActive = useAppStore((s) => s.setActiveConversation)
  const setSidebarMode = useAppStore((s) => s.setSidebarMode)
  const openWorkflow = useWorkflowStore((s) => s.openWorkflow)

  const [workflows, setWorkflows] = useState<WorkflowDocument[] | null>(null)
  const [workflowChoice, setWorkflowChoice] = useState<string | null>()
  const [loadError, setLoadError] = useState('')
  const [loadAttempt, setLoadAttempt] = useState(0)
  const [catalog, setCatalog] = useState<WorkflowExternalAgent[]>([])
  const [title, setTitle] = useState('')
  const [openingCanvas, setOpeningCanvas] = useState(false)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [creating, setCreating] = useState(false)
  const [workspaceMode, setWorkspaceMode] = useState<WorkspaceMode>('sandbox')
  const [boundPath, setBoundPath] = useState('')
  const [pickerOpen, setPickerOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [platform, setPlatform] = useState<ServerPlatform | null>(null)

  // 拉一次服务器平台，决定 boundPath placeholder 文案；失败不阻塞 UI（fallback posix）
  useEffect(() => {
    getServerPlatform()
      .then((p) => setPlatform(p))
      .catch(() => setPlatform('posix'))
  }, [])

  useEffect(() => {
    if (!open) return
    let active = true
    void listWorkflows().then((data) => {
      if (active) setWorkflows(data)
    }).catch((cause) => {
      if (active) {
        setWorkflows([])
        setLoadError(cause instanceof Error ? cause.message : String(cause))
      }
    })
    void fetchWorkflowProviders().then((data) => {
      if (active) setCatalog(data.externalCatalog)
    }).catch(() => {})
    return () => { active = false }
  }, [open, loadAttempt])

  const defaultWorkflow = workflows?.find((workflow) => workflow.isDefault)
  const selectedWorkflowId = workflowChoice === undefined ? defaultWorkflow?.id : workflowChoice
  const selectedWorkflow = workflows?.find((workflow) => workflow.id === selectedWorkflowId)
  const decidingWorkflow = workflows === null && workflowChoice !== null

  const boundPathPlaceholder =
    platform === 'windows' ? 'D:\\projects\\foo' : '/Users/me/projects/foo'

  const mode: 'single' | 'group' = selected.size > 1 ? 'group' : 'single'
  const leadSelected = agents.filter((agent) => selected.has(agent.id) && agent.isOrchestrator).length === 1
  const needsLead = mode === 'group' && !leadSelected

  const toggle = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const reset = () => {
    setSelected(new Set())
    setWorkflows(null)
    setWorkflowChoice(undefined)
    setLoadError('')
    setTitle('')
    setWorkspaceMode('sandbox')
    setBoundPath('')
    setPickerOpen(false)
    setError(null)
  }

  function handleOpenChange(next: boolean) {
    if (!next) reset()
    onOpenChange(next)
  }

  const canCreate = !creating && !openingCanvas && !decidingWorkflow
    && (!!selectedWorkflow || (selected.size > 0 && !needsLead))

  async function editWorkflow() {
    if (!selectedWorkflow) return
    setOpeningCanvas(true)
    setError(null)
    try {
      await openWorkflow(selectedWorkflow.id)
      handleOpenChange(false)
      setSidebarMode('orchestration')
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setOpeningCanvas(false)
    }
  }

  const submit = async () => {
    if (!canCreate) return
    setError(null)

    if (workspaceMode === 'local' && !boundPath.trim()) {
      setError('选了「本地目录」就要填路径')
      return
    }

    setCreating(true)
    try {
      const options = {
        title: title.trim() || undefined,
        boundPath: workspaceMode === 'local' ? boundPath.trim() : undefined,
      }
      const conv = await createConversation(selectedWorkflow
        ? { ...options, workflowId: selectedWorkflow.id }
        : { ...options, mode, agentIds: Array.from(selected) })
      upsertConversation(conv)
      setActive(conv.id)
      handleOpenChange(false)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setCreating(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>新建对话</DialogTitle>
          <DialogDescription>
            {selectedWorkflow ? '按工作流自动关联参与的 Agent。' : '选择 1 个 Agent 创建单聊，选择 2 个或更多创建群聊。'}
          </DialogDescription>
        </DialogHeader>

        <div className="grid gap-3">
          <label className="grid gap-1.5 text-xs font-medium">
            对话标题
            <Input value={title} onChange={(event) => setTitle(event.target.value)} placeholder="留空自动命名" />
          </label>
          <label className="grid gap-1.5 text-xs font-medium">
            工作流编排
            <select className="min-h-9 w-full rounded-md border bg-background px-3 text-sm"
              value={selectedWorkflow?.id ?? (decidingWorkflow ? 'loading' : '')}
              onChange={(event) => { setWorkflowChoice(event.target.value || null); setError(null) }}>
              {decidingWorkflow && <option value="loading" disabled>正在加载工作流…</option>}
              {defaultWorkflow && <option value={defaultWorkflow.id}>★ {defaultWorkflow.name}（全局默认）</option>}
              {workflows?.filter((workflow) => workflow.id !== defaultWorkflow?.id).map((workflow) =>
                <option key={workflow.id} value={workflow.id}>{workflow.name}</option>)}
              <option value="">不使用编排（普通对话）</option>
            </select>
          </label>
          {loadError && <div className="flex flex-wrap items-center gap-2 text-xs">
            <p role="alert" className="text-destructive">无法加载工作流。{loadError}</p>
            <Button type="button" variant="link" size="sm" onClick={() => {
              setLoadError('')
              setWorkflows(null)
              setLoadAttempt((value) => value + 1)
            }}>重试</Button>
          </div>}
          {selectedWorkflow && <div className="grid gap-1.5 rounded-lg border p-3">
            <WorkflowPreview workflow={selectedWorkflow} workflows={workflows ?? []} agents={agents} catalog={catalog} />
            <Button type="button" variant="link" size="sm" disabled={creating || openingCanvas}
              className="h-auto justify-self-start p-0" onClick={() => void editWorkflow()}>
              在画布中编辑
            </Button>
          </div>}
        </div>

        {!selectedWorkflow && !decidingWorkflow && <div className="space-y-2 py-2">
          {agents.length === 0 ? (
            <div className="rounded-md border border-dashed p-6 text-center text-sm text-muted-foreground">
              暂无可用 Agent
              <div className="mt-1 text-xs">点 Sidebar 里的「Agents」入口创建一个，或重启应用</div>
            </div>
          ) : (
            agents.map((a) => {
              const isSelected = selected.has(a.id)
              return (
                <button
                  key={a.id}
                  type="button"
                  onClick={() => toggle(a.id)}
                  className={cn(
                    'flex w-full items-start gap-3 rounded-md border p-3 text-left transition hover:border-foreground/30',
                    isSelected && 'border-primary bg-primary/5',
                  )}
                >
                  <AgentAvatar agent={a} size="lg" />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-medium">{a.name}</span>
                      <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                        {a.adapterName}
                      </span>
                    </div>
                    <p className="mt-0.5 text-xs text-muted-foreground line-clamp-2">
                      {a.description}
                    </p>
                  </div>
                </button>
              )
            })
          )}
        </div>}

        {/* 工作目录 */}
        <div className="space-y-2 border-t pt-3">
          <div className="text-xs font-medium text-muted-foreground">工作目录</div>
          <label className="flex cursor-pointer items-start gap-2 rounded-md border px-3 py-2 transition hover:border-foreground/30">
            <input
              type="radio"
              checked={workspaceMode === 'sandbox'}
              onChange={() => setWorkspaceMode('sandbox')}
              className="mt-0.5 accent-primary"
            />
            <div className="min-w-0 flex-1">
              <div className="text-xs font-medium">沙箱隔离</div>
              <div className="mt-0.5 text-[10px] text-muted-foreground">
                工作目录在 <code className="font-mono">.agenthub-data/</code> 内部，不接触你的真实代码
              </div>
            </div>
          </label>
          <label
            className={cn(
              'flex cursor-pointer items-start gap-2 rounded-md border px-3 py-2 transition hover:border-foreground/30',
              workspaceMode === 'local' && 'border-amber-300 bg-amber-50/40 dark:border-amber-900/50 dark:bg-amber-950/20',
            )}
          >
            <input
              type="radio"
              checked={workspaceMode === 'local'}
              onChange={() => setWorkspaceMode('local')}
              className="mt-0.5 accent-primary"
            />
            <div className="min-w-0 flex-1 space-y-1.5">
              <div className="text-xs font-medium">绑定本地目录</div>
              {workspaceMode === 'local' && (
                <>
                  <div className="flex gap-2">
                    <Input
                      value={boundPath}
                      onChange={(e) => setBoundPath(e.target.value)}
                      placeholder={boundPathPlaceholder}
                      className="flex-1 font-mono text-xs"
                    />
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => setPickerOpen(true)}
                    >
                      <FolderSearch className="mr-1 size-3.5" />
                      浏览
                    </Button>
                  </div>
                  <div className="flex items-start gap-1.5 text-[10px] text-amber-700 dark:text-amber-300">
                    <AlertTriangle className="mt-0.5 size-3 shrink-0" />
                    <span>Agent 将能读写此目录中的真实文件。请确保已 git 备份。</span>
                  </div>
                </>
              )}
            </div>
          </label>
        </div>

        {error && (
          <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800 dark:border-red-900/40 dark:bg-red-950/30 dark:text-red-200">
            {error}
          </div>
        )}

        <DialogFooter>
          <div className="mr-auto text-xs text-muted-foreground">
            {selectedWorkflow ? '参与 Agent 由编排自动关联' : decidingWorkflow ? null
              : needsLead ? '群聊需要选择一位主 Agent（Orchestrator）'
                : `已选 ${selected.size} 位 · 将创建${mode === 'single' ? '单聊' : '群聊'}`}
          </div>
          <Button variant="outline" onClick={() => handleOpenChange(false)}>
            取消
          </Button>
          <Button onClick={() => void submit()} disabled={!canCreate}>
            {creating ? '创建中...' : '创建'}
          </Button>
        </DialogFooter>
      </DialogContent>

      <DirPickerDialog
        open={pickerOpen}
        onOpenChange={setPickerOpen}
        onSelect={(p) => setBoundPath(p)}
      />
    </Dialog>
  )
}
