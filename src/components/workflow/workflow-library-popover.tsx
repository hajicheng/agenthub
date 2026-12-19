'use client'

import { Check, ChevronDown, Copy, Layers, Plus, Search, Star, Trash2, Upload } from 'lucide-react'
import { useMemo, useRef, useState } from 'react'

import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { cn } from '@/lib/utils'
import type { WorkflowDocument } from '@/lib/workflow-model'

interface WorkflowLibraryPopoverProps {
  workflows: Record<string, WorkflowDocument>
  activeWorkflowId: string
  defaultWorkflowId: string | null
  hydrated: boolean
  busy: boolean
  onSelect: (id: string) => void
  onCreate: () => void
  onDuplicate: (id: string) => Promise<void>
  onDelete: (id: string) => void
  onImportJson: (raw: string) => { ok: true; id: string } | { ok: false; error: string }
  onError: (message: string) => void
}

export function WorkflowLibraryPopover({
  workflows,
  activeWorkflowId,
  defaultWorkflowId,
  hydrated,
  busy,
  onSelect,
  onCreate,
  onDuplicate,
  onDelete,
  onImportJson,
  onError,
}: WorkflowLibraryPopoverProps) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)

  const workflowList = useMemo(() => Object.values(workflows), [workflows])
  const filteredWorkflows = useMemo(() => {
    const keyword = query.trim().toLowerCase()
    if (!keyword) return workflowList
    return workflowList.filter((item) => item.name.toLowerCase().includes(keyword))
  }, [query, workflowList])

  const handleOpenChange = (next: boolean) => {
    setOpen(next)
    if (!next) {
      setQuery('')
      setConfirmDeleteId(null)
    }
  }

  const handleDuplicate = async (id: string) => {
    await onDuplicate(id)
    setConfirmDeleteId(null)
  }

  const handleFileChange = (file: File | undefined) => {
    if (!file) return
    void file.text().then((text) => {
      const result = onImportJson(text)
      onError(result.ok ? '' : result.error)
      if (result.ok) handleOpenChange(false)
    }).catch((error) => {
      onError(error instanceof Error ? error.message : String(error))
    })
  }

  return (
    <>
      <Popover open={open} onOpenChange={handleOpenChange}>
        <PopoverTrigger
        aria-label="打开工作流库"
        className={cn(
          'inline-flex h-7 items-center gap-1.5 rounded-lg px-2.5 text-xs font-medium text-white/80 outline-none transition hover:bg-white/10 hover:text-white focus-visible:ring-1 focus-visible:ring-white/30',
          open && 'bg-white/12 text-white',
        )}
      >
        <Layers className="size-3.5 text-white/65" />
        <span>工作流库</span>
        <ChevronDown
          className={cn(
            'size-3 text-white/50 transition-transform duration-150',
            open && 'rotate-180',
          )}
        />
      </PopoverTrigger>

      <PopoverContent
        align="end"
        side="bottom"
        sideOffset={8}
        onPointerDown={(event) => event.stopPropagation()}
        className="nodrag nopan nowheel w-80 gap-0 rounded-2xl border border-white/12 !bg-[#15151a]/96 p-2 !text-white ring-0 shadow-[0_20px_56px_rgba(0,0,0,0.75)] backdrop-blur-2xl"
      >
        <div className="flex items-center justify-between px-2 pt-1 pb-2">
          <div className="flex items-center gap-1.5">
            <span className="text-xs font-medium text-white/90">工作流库</span>
            <span className="rounded-full bg-white/[0.07] px-1.5 py-0.5 text-[10px] tabular-nums text-white/50">
              {workflowList.length}
            </span>
          </div>
          <button
            type="button"
            onClick={() => {
              onCreate()
              handleOpenChange(false)
            }}
            className="inline-flex h-6 items-center gap-1 rounded-md bg-white/10 px-2 text-[11px] font-medium text-white/90 outline-none transition hover:bg-white/18 focus-visible:ring-1 focus-visible:ring-white/30"
          >
            <Plus className="size-3" />
            <span>新建</span>
          </button>
        </div>

        {workflowList.length > 5 && (
          <div className="relative mb-1.5 px-1">
            <Search className="pointer-events-none absolute top-1/2 left-3.5 size-3.5 -translate-y-1/2 text-white/40" />
            <input
              type="text"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="搜索工作流…"
              aria-label="搜索工作流"
              className="h-7 w-full rounded-lg border border-white/10 bg-white/[0.04] pr-2.5 pl-8 text-xs text-white placeholder:text-white/35 outline-none transition focus:border-white/25 focus:bg-white/[0.07]"
            />
          </div>
        )}

        <div
          role="list"
          aria-label="工作流列表"
          className="max-h-60 space-y-0.5 overflow-y-auto px-0.5 py-0.5"
        >
          {filteredWorkflows.length === 0 ? (
            <p className="py-6 text-center text-xs text-white/40">没有匹配的工作流</p>
          ) : (
            filteredWorkflows.map((workflow) => {
              const isActive = workflow.id === activeWorkflowId
              const isDefault = workflow.id === defaultWorkflowId
              const confirmingDelete = confirmDeleteId === workflow.id

              return (
                <div
                  key={workflow.id}
                  role="listitem"
                  className={cn(
                    'group flex items-center gap-1.5 rounded-xl px-2 py-1.5 transition',
                    isActive
                      ? 'bg-white/[0.11] text-white'
                      : 'text-white/75 hover:bg-white/[0.06] hover:text-white',
                  )}
                >
                  <button
                    type="button"
                    aria-current={isActive ? 'true' : undefined}
                    onClick={() => {
                      onSelect(workflow.id)
                      handleOpenChange(false)
                    }}
                    className="flex min-w-0 flex-1 items-center gap-2 text-left outline-none"
                  >
                    <Check
                      className={cn(
                        'size-3.5 shrink-0 transition-opacity',
                        isActive ? 'text-fuchsia-300 opacity-100' : 'opacity-0',
                      )}
                    />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5">
                        <span className="truncate text-xs font-medium" title={workflow.name}>
                          {workflow.name}
                        </span>
                        {isDefault && (
                          <Star
                            aria-label="全局默认工作流"
                            className="size-3 shrink-0 fill-amber-300 text-amber-300"
                          />
                        )}
                      </div>
                      <div className="text-[10px] tabular-nums text-white/40">
                        {workflow.nodes.length} 节点 · {workflow.edges.length} 连线
                      </div>
                    </div>
                  </button>

                  {confirmingDelete ? (
                    <div className="flex shrink-0 items-center gap-1">
                      <button
                        type="button"
                        onClick={() => {
                          onDelete(workflow.id)
                          setConfirmDeleteId(null)
                        }}
                        className="rounded-md bg-red-500/25 px-1.5 py-0.5 text-[11px] font-medium text-red-200 transition hover:bg-red-500/40"
                      >
                        删除
                      </button>
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteId(null)}
                        className="rounded-md bg-white/10 px-1.5 py-0.5 text-[11px] text-white/70 transition hover:bg-white/18 hover:text-white"
                      >
                        取消
                      </button>
                    </div>
                  ) : (
                    <div
                      className={cn(
                        'flex shrink-0 items-center gap-0.5 transition-opacity',
                        isActive
                          ? 'opacity-65 group-hover:opacity-100 group-focus-within:opacity-100'
                          : 'opacity-0 group-hover:opacity-100 group-focus-within:opacity-100',
                      )}
                    >
                      <button
                        type="button"
                        disabled={busy || !hydrated}
                        title="复制工作流"
                        aria-label={`复制「${workflow.name}」`}
                        onClick={() => void handleDuplicate(workflow.id)}
                        className="grid size-6 place-items-center rounded-md text-white/60 transition hover:bg-white/12 hover:text-white disabled:opacity-40"
                      >
                        <Copy className="size-3" />
                      </button>
                      <button
                        type="button"
                        title="删除工作流"
                        aria-label={`删除「${workflow.name}」`}
                        onClick={() => setConfirmDeleteId(workflow.id)}
                        className="grid size-6 place-items-center rounded-md text-white/60 transition hover:bg-red-500/20 hover:text-red-300"
                      >
                        <Trash2 className="size-3" />
                      </button>
                    </div>
                  )}
                </div>
              )
            })
          )}
        </div>

        <div className="my-1.5 border-t border-white/[0.08]" />

        <div className="grid grid-cols-2 gap-1.5 px-0.5 pb-0.5">
          <button
            type="button"
            disabled={busy || !hydrated}
            onClick={() => void handleDuplicate(activeWorkflowId)}
            className="inline-flex h-8 items-center justify-center gap-1.5 rounded-lg border border-white/[0.08] bg-white/[0.04] px-2.5 text-xs text-white/80 outline-none transition hover:bg-white/[0.1] hover:text-white focus-visible:ring-1 focus-visible:ring-white/30 disabled:opacity-40"
          >
            <Copy className="size-3.5 text-white/60" />
            <span>复制当前</span>
          </button>
          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            className="inline-flex h-8 items-center justify-center gap-1.5 rounded-lg border border-white/[0.08] bg-white/[0.04] px-2.5 text-xs text-white/80 outline-none transition hover:bg-white/[0.1] hover:text-white focus-visible:ring-1 focus-visible:ring-white/30"
          >
            <Upload className="size-3.5 text-white/60" />
            <span>导入 JSON</span>
          </button>
        </div>
      </PopoverContent>
      </Popover>

      <input
        ref={fileInputRef}
        type="file"
        accept=".json,application/json"
        aria-label="导入工作流 JSON 文件"
        className="hidden"
        onChange={(event) => {
          handleFileChange(event.currentTarget.files?.[0])
          event.currentTarget.value = ''
        }}
      />
    </>
  )
}
