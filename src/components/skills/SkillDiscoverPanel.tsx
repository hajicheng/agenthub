'use client'

import { Check, Download, GitBranch, RefreshCw, Settings2 } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { type DiscoverSkillItem } from '@/lib/skills-api'
import { useSkillsStore } from '@/stores/skills-store'

export function SkillDiscoverPanel({
  onOpenRepos,
}: {
  onOpenRepos: () => void
}) {
  const discoverItems = useSkillsStore((s) => s.discoverItems)
  const repos = useSkillsStore((s) => s.repos)
  const loadingDiscover = useSkillsStore((s) => s.loadingDiscover)
  const searchQuery = useSkillsStore((s) => s.searchQuery)
  const loadRepos = useSkillsStore((s) => s.loadRepos)
  const loadDiscover = useSkillsStore((s) => s.loadDiscover)
  const createNewSkill = useSkillsStore((s) => s.createNewSkill)
  const setError = useSkillsStore((s) => s.setError)

  const [installingKey, setInstallingKey] = useState<string | null>(null)

  useEffect(() => {
    void loadRepos()
    void loadDiscover(false)
  }, [loadRepos, loadDiscover])

  const filtered = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    if (!q) return discoverItems
    return discoverItems.filter(
      (item) =>
        item.name.toLowerCase().includes(q) ||
        item.slug.toLowerCase().includes(q) ||
        item.description.toLowerCase().includes(q) ||
        item.repoName.toLowerCase().includes(q),
    )
  }, [discoverItems, searchQuery])

  const handleInstall = async (item: DiscoverSkillItem) => {
    const key = `${item.repoId}:${item.subpath}:${item.slug}`
    setInstallingKey(key)
    try {
      await createNewSkill({
        mode: 'install_git',
        repoUrl: item.repoUrl,
        branch: item.branch,
        subpath: item.subpath,
        slug: item.slug,
        repoId: item.repoId,
      })
      await loadDiscover(false)
    } catch (err) {
      setError(err instanceof Error ? err.message : '安装 Skill 失败')
    } finally {
      setInstallingKey(null)
    }
  }

  if (repos.length === 0 && !loadingDiscover) {
    return (
      <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-border/80 bg-muted/20 px-6 py-16 text-center">
        <GitBranch className="size-8 text-muted-foreground/60" />
        <p className="mt-3 text-sm font-medium">尚未配置远程 Skill 仓库源</p>
        <p className="mt-1 max-w-md text-xs text-muted-foreground">
          添加 GitHub 或 Git 仓库源后，可以在此浏览仓库内所有含 SKILL.md 的技能并一键安装到 SSOT。
        </p>
        <Button size="sm" className="mt-4" onClick={onOpenRepos}>
          <Settings2 className="mr-1.5 size-3.5" />
          管理仓库源
        </Button>
      </div>
    )
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between text-xs text-muted-foreground">
        <span>
          共 {repos.length} 个仓库源，发现 {filtered.length} 个 Skill
        </span>
        <div className="flex items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={loadingDiscover}
            onClick={() => void loadDiscover(true)}
          >
            <RefreshCw className={`mr-1.5 size-3.5 ${loadingDiscover ? 'animate-spin' : ''}`} />
            刷新索引
          </Button>
          <Button size="sm" variant="outline" onClick={onOpenRepos}>
            <Settings2 className="mr-1.5 size-3.5" />
            管理仓库源
          </Button>
        </div>
      </div>

      {filtered.length === 0 ? (
        <div className="rounded-xl border border-dashed border-border py-12 text-center text-xs text-muted-foreground">
          {loadingDiscover ? '正在拉取仓库索引...' : '没有匹配的远端 Skill'}
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
          {filtered.map((item) => {
            const key = `${item.repoId}:${item.subpath}:${item.slug}`
            const isInstalling = installingKey === key
            return (
              <div
                key={key}
                className="flex flex-col justify-between rounded-xl border border-border bg-card p-4 transition hover:border-primary/40"
              >
                <div>
                  <div className="flex items-start justify-between gap-2">
                    <h3 className="truncate text-sm font-semibold">{item.name}</h3>
                    <Badge variant="secondary" className="shrink-0 text-[10px]">
                      {item.repoName}
                    </Badge>
                  </div>
                  <p className="mt-1 line-clamp-2 text-xs text-muted-foreground">
                    {item.description || item.subpath || item.slug}
                  </p>
                </div>
                <div className="mt-3 flex items-center justify-between gap-2 border-t border-border/60 pt-2.5">
                  <span className="truncate font-mono text-[11px] text-muted-foreground">
                    {item.subpath || item.slug}
                  </span>
                  {item.installed ? (
                    <Badge variant="outline" className="gap-1 text-emerald-600 dark:text-emerald-400">
                      <Check className="size-3" />
                      已安装
                    </Badge>
                  ) : (
                    <Button
                      size="sm"
                      variant="default"
                      disabled={isInstalling}
                      onClick={() => void handleInstall(item)}
                    >
                      <Download className="mr-1.5 size-3.5" />
                      {isInstalling ? '安装中...' : '安装'}
                    </Button>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
