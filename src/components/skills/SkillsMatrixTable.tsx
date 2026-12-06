'use client'

import {
  AlertTriangle,
  ArrowUpCircle,
  FileEdit,
  FolderOpen,
  MoreHorizontal,
  Trash2,
} from 'lucide-react'
import { useState } from 'react'

import { TargetIcon } from '@/components/skills/TargetIcon'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip'
import {
  openSkillDir,
  SkillConflictError,
  type SkillRecord,
  type SkillTarget,
} from '@/lib/skills-api'
import { cn } from '@/lib/utils'
import { useSkillsStore } from '@/stores/skills-store'

interface ConflictDialogState {
  skillId: string
  skillName: string
  targetId: string
  targetName: string
  enabled: boolean
  message: string
}

export function SkillsMatrixTable({
  skills,
  targets,
}: {
  skills: SkillRecord[]
  targets: SkillTarget[]
}) {
  const selectedSkillIds = useSkillsStore((s) => s.selectedSkillIds)
  const toggleSelectSkill = useSkillsStore((s) => s.toggleSelectSkill)
  const selectAllSkills = useSkillsStore((s) => s.selectAllSkills)
  const clearSelection = useSkillsStore((s) => s.clearSelection)
  const setEditingSkillId = useSkillsStore((s) => s.setEditingSkillId)
  const toggleDeployment = useSkillsStore((s) => s.toggleDeployment)
  const removeSkill = useSkillsStore((s) => s.removeSkill)
  const updateSkill = useSkillsStore((s) => s.updateSkill)
  const setError = useSkillsStore((s) => s.setError)

  const [conflict, setConflict] = useState<ConflictDialogState | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<SkillRecord | null>(null)
  const [busyCell, setBusyCell] = useState<string | null>(null)
  const [updatingId, setUpdatingId] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)

  const allVisibleSelected =
    skills.length > 0 && skills.every((sk) => selectedSkillIds.includes(sk.id))

  const handleToggleAll = (checked: boolean) => {
    if (checked) selectAllSkills(skills.map((s) => s.id))
    else clearSelection()
  }

  const handleToggleCell = async (
    skill: SkillRecord,
    target: SkillTarget,
    nextEnabled: boolean,
    force = false,
  ) => {
    const cellKey = `${skill.id}:${target.id}`
    setBusyCell(cellKey)
    try {
      await toggleDeployment(skill.id, target.id, nextEnabled, force)
    } catch (err) {
      if (err instanceof SkillConflictError && !force) {
        setConflict({
          skillId: skill.id,
          skillName: skill.name,
          targetId: target.id,
          targetName: target.name,
          enabled: nextEnabled,
          message: err.message,
        })
      } else {
        setError(err instanceof Error ? err.message : '切换同步状态失败')
      }
    } finally {
      setBusyCell(null)
    }
  }

  const confirmForceToggle = async () => {
    if (!conflict) return
    const current = conflict
    setConflict(null)
    const skill = skills.find((s) => s.id === current.skillId)
    const target = targets.find((t) => t.id === current.targetId)
    if (!skill || !target) return
    await handleToggleCell(skill, target, current.enabled, true)
  }

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return
    setDeleting(true)
    try {
      await removeSkill(deleteTarget.id, true)
      setDeleteTarget(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : '删除 Skill 失败')
    } finally {
      setDeleting(false)
    }
  }

  const handleUpdateSkill = async (skillId: string) => {
    setUpdatingId(skillId)
    try {
      await updateSkill(skillId)
    } catch (err) {
      setError(err instanceof Error ? err.message : '更新 Skill 失败')
    } finally {
      setUpdatingId(null)
    }
  }

  const handleOpenDir = async (skillId: string) => {
    try {
      await openSkillDir(skillId)
    } catch (err) {
      setError(err instanceof Error ? err.message : '打开目录失败')
    }
  }

  if (skills.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-border/80 bg-muted/20 px-6 py-16 text-center">
        <p className="text-sm font-medium text-foreground">暂无匹配的受管 Skill</p>
        <p className="mt-1 text-xs text-muted-foreground">
          点击右上角「添加 Skill」新建或导入本地目录，或切换到「发现」从远程仓库安装。
        </p>
      </div>
    )
  }

  // Min width ensures horizontal scrolling only when many columns exist, while keeping Name column compact
  const minTableWidth = 300 + targets.length * 42 + 36

  return (
    <TooltipProvider delay={150}>
      <div className="overflow-x-auto rounded-xl border border-border bg-card">
        <div style={{ minWidth: `${minTableWidth}px` }}>
          {/* Header row */}
          <div className="flex items-center border-b border-border bg-muted/50 px-3 py-2 text-xs">
            <div className="sticky left-0 z-20 flex w-[280px] shrink-0 items-center gap-2.5 bg-muted/95 pr-3 sm:w-[310px]">
              <Checkbox
                checked={allVisibleSelected}
                onCheckedChange={(v) => handleToggleAll(Boolean(v))}
                aria-label="全选"
                className="size-[16px] rounded-[4px]"
              />
              <span className="font-medium text-muted-foreground">名称</span>
            </div>

            <div className="flex min-w-0 flex-1 items-center justify-between">
              {targets.map((target) => (
                <div
                  key={target.id}
                  className="flex min-w-[40px] flex-1 flex-col items-center justify-center gap-0.5"
                >
                  <Tooltip>
                    <TooltipTrigger
                      render={
                        <div className="inline-flex cursor-default flex-col items-center gap-0.5">
                          <TargetIcon
                            icon={target.icon}
                            avatar={target.avatar}
                            detected={target.detected}
                          />
                          <span className="text-[11px] font-medium leading-none tabular-nums text-muted-foreground">
                            {target.enabledCount}
                          </span>
                        </div>
                      }
                    />
                    <TooltipContent side="top" className="max-w-xs">
                      <div className="space-y-0.5 text-left">
                        <div className="font-medium">
                          {target.name}
                          {!target.detected && '（未检测到目录）'}
                        </div>
                        <div className="break-all text-[11px] opacity-80">
                          {target.description ||
                            target.skillsDir ||
                            '运行时按需注入（read_skill 工具）'}
                        </div>
                      </div>
                    </TooltipContent>
                  </Tooltip>
                </div>
              ))}
              <div className="w-8 shrink-0" />
            </div>
          </div>

          {/* Data rows */}
          <div className="divide-y divide-border/70">
            {skills.map((skill) => {
              const isSelected = selectedSkillIds.includes(skill.id)
              return (
                <div
                  key={skill.id}
                  className={cn(
                    'group flex items-center px-3 py-2.5 transition-colors hover:bg-muted/35',
                    isSelected && 'bg-primary/5',
                  )}
                >
                  {/* Fixed compact Name column tightly adjacent to matrix columns */}
                  <div className="sticky left-0 z-10 flex w-[280px] shrink-0 items-center gap-2.5 overflow-hidden bg-card/95 pr-3 group-hover:bg-muted/35 sm:w-[310px]">
                    <Checkbox
                      checked={isSelected}
                      onCheckedChange={() => toggleSelectSkill(skill.id)}
                      aria-label={`选择 ${skill.name}`}
                      className="size-[16px] shrink-0 rounded-[4px]"
                    />
                    <button
                      type="button"
                      onClick={() => setEditingSkillId(skill.id)}
                      className="min-w-0 flex-1 text-left"
                    >
                      <div className="flex items-center gap-1.5 overflow-hidden">
                        <span className="truncate text-[13px] font-medium text-foreground hover:text-primary">
                          {skill.name}
                        </span>
                        <span className="shrink-0 text-[11px] text-muted-foreground">
                          {skill.sourceType === 'git'
                            ? skill.repoName || '仓库'
                            : skill.sourceType === 'imported'
                              ? '本地'
                              : '本地'}
                        </span>
                        {skill.hasUpdate && (
                          <span
                            title="远端有新版本可更新"
                            className="inline-flex size-2 shrink-0 rounded-full bg-amber-500"
                          />
                        )}
                      </div>
                      <p
                        title={skill.description || skill.slug}
                        className="mt-0.5 truncate text-xs text-muted-foreground"
                      >
                        {skill.description || skill.slug}
                      </p>
                    </button>
                  </div>

                  {/* Evenly spaced matrix columns aligned with header */}
                  <div className="flex min-w-0 flex-1 items-center justify-between">
                    {targets.map((target) => {
                      const dep = skill.deployments[target.id]
                      const checked = Boolean(dep?.enabled)
                      const cellKey = `${skill.id}:${target.id}`
                      const isBusy = busyCell === cellKey
                      const hasErr = dep?.syncStatus === 'error'
                      return (
                        <div
                          key={target.id}
                          className="flex min-w-[40px] flex-1 items-center justify-center"
                        >
                          <Tooltip>
                            <TooltipTrigger
                              render={
                                <span className="inline-flex items-center justify-center">
                                  <Checkbox
                                    checked={checked}
                                    disabled={isBusy}
                                    onCheckedChange={(v) =>
                                      void handleToggleCell(skill, target, Boolean(v))
                                    }
                                    aria-label={`${skill.name} -> ${target.name}`}
                                    className={cn(
                                      'size-[18px] rounded-[5px]',
                                      hasErr && 'border-destructive',
                                    )}
                                  />
                                </span>
                              }
                            />
                            <TooltipContent side="top">
                              {checked
                                ? `${skill.name} · ${target.name}：已启用${
                                    target.skillsDir ? `（${dep?.syncMode ?? 'junction'}）` : ''
                                  }${dep?.lastError ? ` · ${dep.lastError}` : ''}`
                                : `${skill.name} · ${target.name}：未启用`}
                            </TooltipContent>
                          </Tooltip>
                        </div>
                      )
                    })}

                    <div className="flex w-8 shrink-0 items-center justify-end">
                      <DropdownMenu>
                        <DropdownMenuTrigger
                          render={
                            <Button
                              size="icon-sm"
                              variant="ghost"
                              className="size-7 text-muted-foreground hover:text-foreground"
                              aria-label="更多操作"
                            >
                              <MoreHorizontal className="size-4" />
                            </Button>
                          }
                        />
                        <DropdownMenuContent align="end" className="w-40">
                          <DropdownMenuItem onClick={() => setEditingSkillId(skill.id)}>
                            <FileEdit className="size-3.5" />
                            编辑 SKILL.md
                          </DropdownMenuItem>
                          <DropdownMenuItem onClick={() => void handleOpenDir(skill.id)}>
                            <FolderOpen className="size-3.5" />
                            打开所在目录
                          </DropdownMenuItem>
                          {skill.sourceType === 'git' && (
                            <DropdownMenuItem
                              disabled={updatingId === skill.id}
                              onClick={() => void handleUpdateSkill(skill.id)}
                            >
                              <ArrowUpCircle className="size-3.5" />
                              {updatingId === skill.id ? '更新中...' : '拉取远端更新'}
                            </DropdownMenuItem>
                          )}
                          <DropdownMenuSeparator />
                          <DropdownMenuItem
                            variant="destructive"
                            onClick={() => setDeleteTarget(skill)}
                          >
                            <Trash2 className="size-3.5" />
                            卸载删除
                          </DropdownMenuItem>
                        </DropdownMenuContent>
                      </DropdownMenu>
                    </div>
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      </div>

      {/* 409 Conflict confirmation dialog */}
      <Dialog open={!!conflict} onOpenChange={(open) => !open && setConflict(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <AlertTriangle className="size-4 text-amber-500" />
              同步冲突确认
            </DialogTitle>
            <DialogDescription>{conflict?.message}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConflict(null)}>
              取消
            </Button>
            <Button variant="destructive" onClick={() => void confirmForceToggle()}>
              {conflict?.enabled ? '强制覆盖并链接' : '强制移除'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Delete skill confirmation dialog */}
      <Dialog open={!!deleteTarget} onOpenChange={(open) => !open && setDeleteTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>卸载删除 Skill</DialogTitle>
            <DialogDescription>
              确定要删除「{deleteTarget?.name}」吗？系统会先安全移除各目标工具中的同步链接，再删除
              AgentHub 中心仓中的文件，无法恢复。
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDeleteTarget(null)}>
              取消
            </Button>
            <Button
              variant="destructive"
              disabled={deleting}
              onClick={() => void handleConfirmDelete()}
            >
              {deleting ? '删除中...' : '确认删除'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </TooltipProvider>
  )
}
