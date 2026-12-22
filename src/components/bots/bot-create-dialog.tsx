'use client'

import { ChevronDown, FolderOpen, Monitor, Plus, Shield, Workflow, X } from 'lucide-react'
import { useEffect, useState } from 'react'

import { recentPaths } from '@/components/chat/composer/ComposerWorkspaceControl'
import { DirPickerDialog } from '@/components/dir-picker-dialog'
import { APPROVAL_MODES } from '@/components/RuntimeControls'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { WorkflowPreview } from '@/components/workflow/workflow-preview'
import { createBot, fetchAgents, getServerPlatform } from '@/lib/api'
import type { WorkflowDocument } from '@/lib/workflow-model'
import { ensureWorkflowAgent, fetchWorkflowProviders, listWorkflows } from '@/lib/ws/workflow-ws-service'
import type { ApprovalMode } from '@/shared/types'
import { useAgentList, useAppStore } from '@/stores/app-store'

import { AvatarPicker } from './bot-avatar'
import { BotAgentPicker, botTargets, type BotChoice, type Directory } from './bot-agent-picker'
import { REVIEW_SOUL_TEMPLATE } from './bot-settings-dialog'

function ProjectPicker({ path, onChange }: { path?: string; onChange: (path?: string) => void }) {
  const [open, setOpen] = useState(false)
  const [browse, setBrowse] = useState(false)
  const [projects, setProjects] = useState<string[]>([])
  return <>
    <div className="flex min-w-0 items-center gap-1">
      <Popover open={open} onOpenChange={(next) => { if (next) setProjects(recentPaths()); setOpen(next) }}>
        <PopoverTrigger title={path} className="flex min-w-0 items-center gap-1.5 rounded-full border border-dashed px-3 py-1.5 text-xs text-muted-foreground hover:bg-muted">
          {path ? <FolderOpen className="size-3.5 shrink-0" /> : <Plus className="size-3.5" />}
          <span className="truncate">{path ?? '关联到项目'}</span>
        </PopoverTrigger>
        <PopoverContent align="start" className="max-w-[85vw] gap-1 p-1.5">
          <button type="button" className="flex items-center gap-2 rounded-md p-2 text-sm hover:bg-muted"
            onClick={() => { setOpen(false); setBrowse(true) }}><FolderOpen className="size-4" />打开本地目录…</button>
          {projects.length > 0 && <span className="border-t px-2 pt-2 text-xs text-muted-foreground">最近的项目</span>}
          {projects.map((item) => <button key={item} type="button" title={item}
            className="truncate rounded-md p-2 text-left text-xs hover:bg-muted"
            onClick={() => { onChange(item); setOpen(false) }}>{item}</button>)}
        </PopoverContent>
      </Popover>
      {path && <button type="button" aria-label="解除项目关联" onClick={() => onChange()}><X className="size-4" /></button>}
    </div>
    {browse && <DirPickerDialog open onOpenChange={setBrowse} onSelect={onChange} />}
  </>
}

export function BotCreateDialog({ onOpenChange, publishWorkflow }: {
  onOpenChange: (open: boolean) => void
  publishWorkflow?: WorkflowDocument
}) {
  const agents = useAgentList()
  const [directory, setDirectory] = useState<Directory>()
  const [machine, setMachine] = useState('本机')
  const [name, setName] = useState(publishWorkflow?.name.slice(0, 100) ?? '')
  const [purpose, setPurpose] = useState('')
  const [avatar, setAvatar] = useState('penguin')
  const [choice, setChoice] = useState<BotChoice>()
  const [policy, setPolicy] = useState<ApprovalMode>('ask')
  const [policyOpen, setPolicyOpen] = useState(false)
  const [path, setPath] = useState<string>()
  const [workflows, setWorkflows] = useState<WorkflowDocument[]>([])
  const [workflowMode, setWorkflowMode] = useState(!!publishWorkflow)
  const [workflowId, setWorkflowId] = useState('')
  const [warning, setWarning] = useState('')
  const [error, setError] = useState('')
  const [uploading, setUploading] = useState(false)
  const [creating, setCreating] = useState(false)

  useEffect(() => {
    let active = true
    void getServerPlatform().then((platform) => {
      if (active) setMachine(platform === 'windows' ? '本地 Windows' : '本地 POSIX')
    }).catch(() => {})
    void fetchWorkflowProviders().then((data) => {
      if (active) setDirectory(data)
    }).catch(() => { if (active) setWarning('暂时无法读取外部模型，可使用已配置的智能体。') })
    void listWorkflows().then((data) => {
      if (active) setWorkflows(data)
    }).catch(() => { if (active) setWarning('无法加载编排库，请重新打开窗口重试。') })
    return () => { active = false }
  }, [])

  const targets = botTargets(agents, directory)
  const selected = choice ? targets.find((item) => item.id === choice.id)
    : targets.find((item) => item.id === 'ag_orchestrator') ?? targets[0]
  const workflow = publishWorkflow ?? (workflowMode ? workflows.find((item) => item.id === workflowId) : undefined)
  const ready = name.trim() && !creating && !uploading && (workflowMode ? !!workflow : !!selected)

  async function submit() {
    if (!ready) return
    setCreating(true)
    setError('')
    try {
      const store = useAppStore.getState()
      let agentId = selected?.id
      if (!workflow && selected?.needsAgent && selected.providerInstanceId) {
        agentId = (await ensureWorkflowAgent(selected.providerInstanceId)).id
        store.setAgents(await fetchAgents())
      }
      if (!workflow && !agentId) throw new Error('请重新选择智能体')
      const created = await createBot(workflow
        ? {
            name: name.trim(),
            avatar,
            purpose: purpose.trim(),
            boundPath: path,
            approvalMode: policy,
            workflowId: workflow.id,
            workflowRevision: workflow.revision ?? 0,
          }
        : {
            name: name.trim(),
            avatar,
            purpose: purpose.trim(),
            boundPath: path,
            approvalMode: policy,
            agentId: agentId!,
            ...(choice?.modelId ? { modelId: choice.modelId } : {}),
            ...(choice?.reasoningEffort ? { reasoningEffort: choice.reasoningEffort } : {}),
          })
      store.upsertBot(created.bot)
      store.upsertConversation(created.conversation)
      store.setActiveConversation(created.conversation.id)
      store.setSidebarCollapsed(false)
      store.setSidebarMode('bots')
      onOpenChange(false)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
      setCreating(false)
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!creating) onOpenChange(open) }}>
      <DialogContent className="max-h-[92dvh] gap-0 overflow-y-auto rounded-2xl p-0 shadow-2xl sm:max-w-[510px]">
        <div className="min-w-0 bg-linear-to-b from-sky-100/90 via-transparent to-transparent px-5 pt-5 sm:px-6 dark:from-sky-900/35">
          <DialogTitle className="text-base font-semibold">{publishWorkflow ? '发布为 Bot' : '新建 Bot'}</DialogTitle>
          <DialogDescription className="sr-only">设置 Bot 的身份、职责、智能体和工作目录</DialogDescription>
          <div className="mt-5 flex items-center gap-4">
            <AvatarPicker value={avatar} onChange={setAvatar} onError={setError} onBusy={setUploading} />
            <input aria-label="Bot 名称" placeholder="名称" maxLength={100} value={name}
              onChange={(event) => setName(event.target.value)}
              className="min-w-0 flex-1 bg-transparent text-[23px] font-semibold tracking-tight outline-none placeholder:text-muted-foreground/80" />
          </div>
          <textarea aria-label="职责" placeholder="它是谁，负责做什么（保存为初始 SOUL.md）" value={purpose} maxLength={4000}
            onChange={(event) => setPurpose(event.target.value)}
            className="mt-4 block min-h-24 w-full resize-y rounded-xl border bg-background/80 px-3.5 py-3 text-sm leading-relaxed shadow-xs outline-none placeholder:text-muted-foreground focus:border-ring focus:ring-2 focus:ring-ring/20 sm:min-h-32" />
          <div className="mt-1.5 flex items-center justify-between gap-2 text-[11px] text-muted-foreground">
            <span>{purpose.trim() ? '将原样写入 SOUL.md，不会自动扩写' : '留空也可创建，建议补充职责或使用模板'}</span>
            <button
              type="button"
              className="shrink-0 text-primary hover:underline"
              onClick={() => setPurpose(REVIEW_SOUL_TEMPLATE)}
            >
              填入审查模板
            </button>
          </div>
        </div>
        <div className="grid min-w-0 gap-4 px-5 py-4 sm:px-6">
          <div className="grid grid-cols-2 gap-3">
            <div className="min-w-0">
              <div className="mb-1.5 text-xs text-muted-foreground">电脑</div>
              <div title="当前仅支持本机执行" className="flex h-10 items-center gap-2 rounded-lg border bg-background px-3 text-sm shadow-xs">
                <Monitor className="size-4 shrink-0 text-muted-foreground" /><span className="truncate">{machine}</span>
              </div>
            </div>
            <div className="min-w-0">
              <div className="mb-1.5 text-xs text-muted-foreground">{workflowMode ? '工作流编排' : '智能体'}</div>
              {workflowMode ? <select aria-label="工作流编排" value={workflow?.id ?? ''} disabled={!!publishWorkflow}
                onChange={(event) => setWorkflowId(event.target.value)}
                className="h-10 w-full rounded-lg border bg-background px-2 text-sm shadow-xs">
                {publishWorkflow ? <option value={publishWorkflow.id}>{publishWorkflow.name}</option> :
                  <><option value="">选择编排…</option>{workflows.map((doc) => <option key={doc.id} value={doc.id}>{doc.name}</option>)}</>}
              </select> : <BotAgentPicker targets={targets} selected={selected} choice={choice} onChange={setChoice} />}
            </div>
          </div>
          {workflow && <div className="grid gap-2 rounded-lg border p-3">
            <WorkflowPreview workflow={workflow} workflows={workflows} agents={agents} catalog={directory?.externalCatalog ?? []} />
            <p className="text-xs text-muted-foreground">将复制当前编排，模型和权限沿用节点配置。副本仅由消息触发。</p>
          </div>}
          <div className="flex min-w-0 items-center justify-between gap-3">
            <ProjectPicker path={path} onChange={setPath} />
            {!publishWorkflow && <button type="button" onClick={() => { setWorkflowMode(!workflowMode); setError('') }}
              className="flex shrink-0 items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
              <Workflow className="size-3.5" />{workflowMode ? '改用智能体' : '使用编排'}
            </button>}
          </div>
          {warning && <p className="text-xs text-muted-foreground">{warning}</p>}
          {error && <p role="alert" className="text-xs break-words text-destructive">{error}</p>}
        </div>
        <div className="flex min-w-0 flex-wrap items-center justify-between gap-2 border-t bg-muted/20 px-5 py-3.5 sm:px-6">
          <Popover open={policyOpen} onOpenChange={setPolicyOpen}>
            <PopoverTrigger className="flex items-center gap-1.5 rounded-md py-1 text-xs text-muted-foreground hover:text-foreground">
              <Shield className="size-3.5" />权限 · {APPROVAL_MODES[policy].label.split(' / ')[0]}<ChevronDown className="size-3" />
            </PopoverTrigger>
            <PopoverContent align="start" className="w-[min(20rem,85vw)] gap-1 p-1.5">
              {(Object.keys(APPROVAL_MODES) as ApprovalMode[]).map((mode) => <button key={mode} type="button"
                aria-pressed={policy === mode} onClick={() => { setPolicy(mode); setPolicyOpen(false) }}
                className="grid gap-1 rounded-md p-2 text-left text-sm hover:bg-muted aria-pressed:bg-muted">
                {APPROVAL_MODES[mode].label}
                <span className="text-xs text-muted-foreground">{APPROVAL_MODES[mode].detail}</span>
              </button>)}
            </PopoverContent>
          </Popover>
          <div className="flex items-center gap-2">
            <Button variant="ghost" disabled={creating} onClick={() => onOpenChange(false)}>取消</Button>
            <Button disabled={!ready} onClick={() => void submit()}>{creating ? '创建中…' : publishWorkflow ? '发布并打开' : '创建 Bot'}</Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
