'use client'

import { FolderInput, GitBranch, Plus } from 'lucide-react'
import { useState } from 'react'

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
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { useSkillsStore } from '@/stores/skills-store'

export type AddSkillMode = 'create' | 'import_dir' | 'install_git'

export function AddSkillDialog({
  open,
  initialMode = 'create',
  onOpenChange,
}: {
  open: boolean
  initialMode?: AddSkillMode
  onOpenChange: (open: boolean) => void
}) {
  const targets = useSkillsStore((s) => s.targets)
  const createNewSkill = useSkillsStore((s) => s.createNewSkill)

  const [mode, setMode] = useState<AddSkillMode>(initialMode)
  const [slug, setSlug] = useState('')
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [sourceDir, setSourceDir] = useState('')
  const [repoUrl, setRepoUrl] = useState('')
  const [branch, setBranch] = useState('main')
  const [subpath, setSubpath] = useState('')
  const [targetIds, setTargetIds] = useState<string[]>(['agenthub-builtin'])
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const toggleTarget = (id: string) => {
    setTargetIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)
    setSubmitting(true)
    try {
      if (mode === 'create') {
        if (!slug.trim()) throw new Error('请输入 Skill 目录标识（slug）')
        await createNewSkill({
          mode: 'create',
          slug: slug.trim(),
          name: name.trim() || undefined,
          description: description.trim(),
          targetIds,
        })
      } else if (mode === 'import_dir') {
        if (!sourceDir.trim()) throw new Error('请输入包含 SKILL.md 的本地目录路径')
        await createNewSkill({
          mode: 'import_dir',
          sourceDir: sourceDir.trim(),
          slug: slug.trim() || undefined,
          targetIds,
        })
      } else {
        if (!repoUrl.trim()) throw new Error('请输入 https:// Git 仓库地址')
        await createNewSkill({
          mode: 'install_git',
          repoUrl: repoUrl.trim(),
          branch: branch.trim() || 'main',
          subpath: subpath.trim(),
          slug: slug.trim() || undefined,
          targetIds,
        })
      }
      onOpenChange(false)
    } catch (err) {
      setError(err instanceof Error ? err.message : '操作失败')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>添加 Skill</DialogTitle>
          <DialogDescription>
            所有 Skill 将统一保存到 AgentHub SSOT 中心仓，并按勾选自动同步到各目标工具。
          </DialogDescription>
        </DialogHeader>

        <div className="grid grid-cols-3 gap-1.5 rounded-lg bg-muted p-1">
          <button
            type="button"
            onClick={() => setMode('create')}
            className={`flex items-center justify-center gap-1.5 rounded-md px-2 py-1.5 text-xs font-medium transition ${
              mode === 'create'
                ? 'bg-background text-foreground shadow-2xs'
                : 'text-muted-foreground hover:text-foreground'
            }`}
          >
            <Plus className="size-3.5" />
            新建空白
          </button>
          <button
            type="button"
            onClick={() => setMode('import_dir')}
            className={`flex items-center justify-center gap-1.5 rounded-md px-2 py-1.5 text-xs font-medium transition ${
              mode === 'import_dir'
                ? 'bg-background text-foreground shadow-2xs'
                : 'text-muted-foreground hover:text-foreground'
            }`}
          >
            <FolderInput className="size-3.5" />
            导入目录
          </button>
          <button
            type="button"
            onClick={() => setMode('install_git')}
            className={`flex items-center justify-center gap-1.5 rounded-md px-2 py-1.5 text-xs font-medium transition ${
              mode === 'install_git'
                ? 'bg-background text-foreground shadow-2xs'
                : 'text-muted-foreground hover:text-foreground'
            }`}
          >
            <GitBranch className="size-3.5" />
            Git 安装
          </button>
        </div>

        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-3">
          {mode === 'create' && (
            <>
              <div className="space-y-1">
                <label className="text-xs font-medium">目录标识（slug）*</label>
                <Input
                  value={slug}
                  onChange={(e) => setSlug(e.target.value)}
                  placeholder="例如：diagnosing-bugs"
                />
              </div>
              <div className="space-y-1">
                <label className="text-xs font-medium">显示名称</label>
                <Input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="留空默认与 slug 相同"
                />
              </div>
              <div className="space-y-1">
                <label className="text-xs font-medium">简介（description）</label>
                <Textarea
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder="简述该 Skill 的适用场景与作用"
                  rows={3}
                />
              </div>
            </>
          )}

          {mode === 'import_dir' && (
            <>
              <div className="space-y-1">
                <label className="text-xs font-medium">本地 Skill 目录路径 *</label>
                <Input
                  value={sourceDir}
                  onChange={(e) => setSourceDir(e.target.value)}
                  placeholder="例如：C:/Users/you/my-skills/code-review"
                />
                <p className="text-[11px] text-muted-foreground">
                  目录下必须包含 SKILL.md（或 skill.md），附属文件将一并复制到 SSOT。
                </p>
              </div>
              <div className="space-y-1">
                <label className="text-xs font-medium">自定义 slug（可选）</label>
                <Input
                  value={slug}
                  onChange={(e) => setSlug(e.target.value)}
                  placeholder="留空默认使用原目录名"
                />
              </div>
            </>
          )}

          {mode === 'install_git' && (
            <>
              <div className="space-y-1">
                <label className="text-xs font-medium">Git 仓库 URL（仅 https://）*</label>
                <Input
                  value={repoUrl}
                  onChange={(e) => setRepoUrl(e.target.value)}
                  placeholder="https://github.com/owner/skills-repo"
                />
              </div>
              <div className="grid grid-cols-2 gap-2.5">
                <div className="space-y-1">
                  <label className="text-xs font-medium">分支</label>
                  <Input
                    value={branch}
                    onChange={(e) => setBranch(e.target.value)}
                    placeholder="main"
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-xs font-medium">仓库内子路径（可选）</label>
                  <Input
                    value={subpath}
                    onChange={(e) => setSubpath(e.target.value)}
                    placeholder="例如：skills/tdd"
                  />
                </div>
              </div>
              <div className="space-y-1">
                <label className="text-xs font-medium">自定义 slug（可选）</label>
                <Input
                  value={slug}
                  onChange={(e) => setSlug(e.target.value)}
                  placeholder="留空自动提取"
                />
              </div>
            </>
          )}

          <div className="space-y-1.5">
            <label className="text-xs font-medium text-muted-foreground">初始启用目标（Agent / 工具）</label>
            <div className="flex max-h-28 flex-wrap gap-2 overflow-y-auto">
              {targets.slice(0, 12).map((t) => (
                <label
                  key={t.id}
                  className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-border px-2 py-1 text-xs hover:bg-muted/50"
                >
                  <Checkbox
                    checked={targetIds.includes(t.id)}
                    onCheckedChange={() => toggleTarget(t.id)}
                  />
                  <span>{t.avatar ? `${t.avatar} ${t.name}` : t.name}</span>
                </label>
              ))}
            </div>
          </div>

          {error && (
            <div className="rounded-md bg-destructive/10 px-3 py-2 text-xs text-destructive">
              {error}
            </div>
          )}

          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              取消
            </Button>
            <Button type="submit" disabled={submitting}>
              {submitting ? '处理中...' : '确认添加'}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
