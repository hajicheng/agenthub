'use client'

import { markdown } from '@codemirror/lang-markdown'
import { githubDark, githubLight } from '@uiw/codemirror-theme-github'
import CodeMirror from '@uiw/react-codemirror'
import { FileText, FolderOpen, Save, X } from 'lucide-react'
import { useTheme } from 'next-themes'
import { useEffect, useState } from 'react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  fetchSkillDetail,
  openSkillDir,
  updateSkillContent,
  type SkillDetail,
} from '@/lib/skills-api'
import { useSkillsStore } from '@/stores/skills-store'

export function SkillEditorDrawer() {
  const editingSkillId = useSkillsStore((s) => s.editingSkillId)
  const setEditingSkillId = useSkillsStore((s) => s.setEditingSkillId)
  const loadOverview = useSkillsStore((s) => s.loadOverview)
  const setNotice = useSkillsStore((s) => s.setNotice)
  const setError = useSkillsStore((s) => s.setError)

  const { resolvedTheme } = useTheme()
  const [detail, setDetail] = useState<SkillDetail | null>(null)
  const [draft, setDraft] = useState('')
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!editingSkillId) {
      setDetail(null)
      setDraft('')
      return
    }
    let cancelled = false
    setLoading(true)
    fetchSkillDetail(editingSkillId)
      .then((res) => {
        if (cancelled) return
        setDetail(res)
        setDraft(res.content)
      })
      .catch((err) => {
        if (cancelled) return
        setError(err instanceof Error ? err.message : '加载 Skill 详情失败')
        setEditingSkillId(null)
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [editingSkillId, setEditingSkillId, setError])

  if (!editingSkillId) return null

  const isDirty = detail !== null && draft !== detail.content

  const handleSave = async () => {
    if (!detail) return
    setSaving(true)
    try {
      const updated = await updateSkillContent(detail.id, draft)
      setDetail(updated)
      setDraft(updated.content)
      await loadOverview()
      setNotice('SKILL.md 已保存并同步到已启用目标')
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/35 backdrop-blur-[1px]">
      <div
        className="flex h-full w-full max-w-2xl flex-col border-l border-border bg-background shadow-2xl"
        role="dialog"
        aria-label="编辑 SKILL.md"
      >
        <div className="flex items-center justify-between border-b border-border px-4 py-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <FileText className="size-4 shrink-0 text-primary" />
              <h2 className="truncate text-sm font-semibold">
                {detail?.name ?? '加载中...'}
              </h2>
              {detail && (
                <Badge variant="outline" className="font-mono text-[10px]">
                  {detail.slug}
                </Badge>
              )}
              {isDirty && (
                <Badge variant="secondary" className="text-[10px] text-amber-600">
                  未保存
                </Badge>
              )}
            </div>
            {detail && (
              <p className="mt-0.5 truncate font-mono text-[11px] text-muted-foreground">
                {detail.ssotPath}
              </p>
            )}
          </div>
          <div className="flex items-center gap-1.5">
            {detail && (
              <Button
                size="sm"
                variant="outline"
                onClick={() => void openSkillDir(detail.id)}
              >
                <FolderOpen className="mr-1.5 size-3.5" />
                打开目录
              </Button>
            )}
            <Button
              size="sm"
              disabled={!isDirty || saving}
              onClick={() => void handleSave()}
            >
              <Save className="mr-1.5 size-3.5" />
              {saving ? '保存中...' : '保存'}
            </Button>
            <Button
              size="icon-sm"
              variant="ghost"
              onClick={() => setEditingSkillId(null)}
              aria-label="关闭"
            >
              <X className="size-4" />
            </Button>
          </div>
        </div>

        {detail && detail.files.length > 1 && (
          <div className="flex flex-wrap items-center gap-1.5 border-b border-border/70 bg-muted/30 px-4 py-2 text-[11px] text-muted-foreground">
            <span>目录文件：</span>
            {detail.files.map((f) => (
              <Badge key={f.path} variant="outline" className="font-mono text-[10px] font-normal">
                {f.path}
              </Badge>
            ))}
          </div>
        )}

        <div className="min-h-0 flex-1 overflow-auto">
          {loading ? (
            <div className="flex h-full items-center justify-center text-xs text-muted-foreground">
              正在读取 SKILL.md...
            </div>
          ) : (
            <CodeMirror
              value={draft}
              height="100%"
              className="h-full text-xs"
              theme={resolvedTheme === 'dark' ? githubDark : githubLight}
              extensions={[markdown()]}
              onChange={(val) => setDraft(val)}
            />
          )}
        </div>
      </div>
    </div>
  )
}
