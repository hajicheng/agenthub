'use client'

import { GitBranch, Plus, Trash2 } from 'lucide-react'
import { useEffect, useState } from 'react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { useSkillsStore } from '@/stores/skills-store'

export function SkillReposDialog({
  open,
  onOpenChange,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const repos = useSkillsStore((s) => s.repos)
  const loadRepos = useSkillsStore((s) => s.loadRepos)
  const createRepo = useSkillsStore((s) => s.createRepo)
  const removeRepo = useSkillsStore((s) => s.removeRepo)

  const [repoUrl, setRepoUrl] = useState('')
  const [name, setName] = useState('')
  const [branch, setBranch] = useState('main')
  const [skillsRoot, setSkillsRoot] = useState('')
  const [adding, setAdding] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (open) void loadRepos()
  }, [open, loadRepos])

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!repoUrl.trim()) return
    setError(null)
    setAdding(true)
    try {
      await createRepo({
        repoUrl: repoUrl.trim(),
        name: name.trim() || undefined,
        branch: branch.trim() || 'main',
        skillsRoot: skillsRoot.trim(),
      })
      setRepoUrl('')
      setName('')
      setBranch('main')
      setSkillsRoot('')
    } catch (err) {
      setError(err instanceof Error ? err.message : '添加仓库源失败')
    } finally {
      setAdding(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle>管理 Skill 仓库源</DialogTitle>
          <DialogDescription>
            配置 GitHub 或 HTTPS Git 仓库源，用于「发现」Tab 浏览与一键安装 Skills。
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={(e) => void handleAdd(e)} className="space-y-2.5 rounded-lg border border-border p-3">
          <div className="space-y-1">
            <label className="text-xs font-medium">仓库 URL（https://）*</label>
            <Input
              value={repoUrl}
              onChange={(e) => setRepoUrl(e.target.value)}
              placeholder="https://github.com/anthropics/skills"
            />
          </div>
          <div className="grid grid-cols-3 gap-2">
            <Input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="显示名（可选）"
            />
            <Input
              value={branch}
              onChange={(e) => setBranch(e.target.value)}
              placeholder="分支（main）"
            />
            <Input
              value={skillsRoot}
              onChange={(e) => setSkillsRoot(e.target.value)}
              placeholder="扫描根目录（如 skills）"
            />
          </div>
          {error && <p className="text-xs text-destructive">{error}</p>}
          <div className="flex justify-end">
            <Button type="submit" size="sm" disabled={adding || !repoUrl.trim()}>
              <Plus className="mr-1.5 size-3.5" />
              {adding ? '拉取索引中...' : '添加仓库源'}
            </Button>
          </div>
        </form>

        <div className="max-h-64 space-y-2 overflow-y-auto">
          {repos.length === 0 ? (
            <p className="py-6 text-center text-xs text-muted-foreground">
              暂未配置任何远程仓库源
            </p>
          ) : (
            repos.map((repo) => (
              <div
                key={repo.id}
                className="flex items-center justify-between gap-2 rounded-lg border border-border px-3 py-2"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    <GitBranch className="size-3.5 text-muted-foreground" />
                    <span className="truncate text-sm font-medium">{repo.name}</span>
                    <Badge variant="secondary" className="text-[10px]">
                      {repo.branch}
                    </Badge>
                    <Badge variant="outline" className="text-[10px]">
                      {repo.skillCount} 个 Skill
                    </Badge>
                  </div>
                  <p className="mt-0.5 truncate font-mono text-[11px] text-muted-foreground">
                    {repo.repoUrl}
                    {repo.skillsRoot ? ` / ${repo.skillsRoot}` : ''}
                  </p>
                </div>
                <Button
                  size="icon-sm"
                  variant="ghost"
                  className="text-muted-foreground hover:text-destructive"
                  onClick={() => void removeRepo(repo.id)}
                  aria-label={`删除 ${repo.name}`}
                >
                  <Trash2 className="size-3.5" />
                </Button>
              </div>
            ))
          )}
        </div>
      </DialogContent>
    </Dialog>
  )
}
