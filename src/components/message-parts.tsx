'use client'

import { Copy, Download, ExternalLink, FileText, FolderGit2, Image as ImageIcon, Layers, Loader2, Package, Presentation, Rocket, Sparkles, XCircle } from 'lucide-react'
import type { MouseEvent, ReactNode } from 'react'
import { memo, useEffect, useMemo, useState } from 'react'

import { AttachmentChip } from '@/components/attachment-chip'
import { Button } from '@/components/ui/button'
import { CodeBlock } from '@/components/code-block'
import { ThinkingRow } from '@/components/chat/work-log/ThinkingRow'
import { ToolLogItem } from '@/components/chat/work-log/ToolLogRow'
import { WorkGroup } from '@/components/chat/work-log/WorkGroup'
import { Markdown } from '@/components/markdown'
import { artifactPreviewPath } from '@/lib/artifact-preview'
import { deployConversationArtifact, fetchArtifact } from '@/lib/api'
import { cn } from '@/lib/utils'
import type { MessagePart } from '@/shared/types'
import { useAppStore } from '@/stores/app-store'

// ─── PartList: 调度入口 ─────────────────────────────────
type ClusterItem =
  | { kind: 'part'; part: MessagePart; index: number }
  | { kind: 'cluster'; tools: Array<{ part: Extract<MessagePart, { type: 'tool_use' }>; index: number }> }

function PartListImpl({
  parts,
  conversationId,
  isStreaming = false,
}: {
  parts: MessagePart[]
  conversationId: string
  isStreaming?: boolean
}) {
  // 把 tool_result 按 callId 提前到对应 tool_use 的状态里，并折叠连续的 tool_use
  const { resultByCallId, clusters } = useMemo(() => {
    const results = new Map<string, { result: unknown; isError: boolean }>()
    for (const p of parts) {
      if (p.type === 'tool_result') {
        results.set(p.callId, { result: p.result, isError: p.isError })
      }
    }

    const grouped: ClusterItem[] = []
    let currentCluster: Extract<ClusterItem, { kind: 'cluster' }> | null = null
    parts.forEach((p, i) => {
      if (p.type === 'tool_result') return // 已合并到 tool_use 内
      if (p.type === 'tool_use') {
        if (!currentCluster) {
          currentCluster = { kind: 'cluster', tools: [] }
          grouped.push(currentCluster)
        }
        currentCluster.tools.push({ part: p, index: i })
      } else {
        currentCluster = null
        grouped.push({ kind: 'part', part: p, index: i })
      }
    })

    return { resultByCallId: results, clusters: grouped }
  }, [parts])

  const lastClusterIndex = clusters.length - 1

  return (
    <div className="space-y-1.5">
      {clusters.map((c, i) => {
        if (c.kind === 'part') {
          return (
            <PartRenderer
              key={`p-${c.index}`}
              part={c.part}
              conversationId={conversationId}
              isStreaming={isStreaming && i === lastClusterIndex}
            />
          )
        }
        // tool cluster
        if (c.tools.length === 1) {
          // 单个工具：直接渲染为一行日志，不套折叠头
          const t = c.tools[0]
          return (
            <ToolLogItem
              key={`tool-${t.index}`}
              toolName={t.part.toolName}
              args={t.part.args}
              callId={t.part.callId}
              conversationId={conversationId}
              completion={resultByCallId.get(t.part.callId)}
            />
          )
        }
        return (
          <WorkGroup
            key={`cluster-${i}`}
            tools={c.tools}
            conversationId={conversationId}
            resultByCallId={resultByCallId}
          />
        )
      })}
    </div>
  )
}

export const PartList = memo(PartListImpl)
PartList.displayName = 'PartList'

const PartRenderer = memo(function PartRenderer({
  part,
  conversationId,
  isStreaming,
}: {
  part: MessagePart
  conversationId: string
  isStreaming: boolean
}) {
  switch (part.type) {
    case 'text':
      return <TextPart content={part.content} isStreaming={isStreaming} />
    case 'thinking':
      return <ThinkingRow content={part.content} streaming={isStreaming} />
    case 'code':
      return <CodePart language={part.language} content={part.content} isStreaming={isStreaming} />
    case 'artifact_ref':
      return <ArtifactRefPart artifactId={part.artifactId} />
    case 'deploy_status':
      return <DeployStatusPart deployment={part.deployment} />
    case 'deploy_candidates':
      return <DeployCandidatesPart conversationId={conversationId} candidates={part.candidates} />
    case 'image_attachment':
    case 'file_attachment':
      return (
        <AttachmentChip
          context="message"
          attachment={{
            id: part.attachmentId,
            fileName: part.fileName,
            size: part.size,
            mimeType: part.mimeType,
            kind: part.type === 'image_attachment' ? 'image' : 'file',
          }}
        />
      )
    default:
      return null
  }
})

// ─── Text ──────────────────────────────────────────────
const TextPart = memo(function TextPart({
  content,
  isStreaming,
}: {
  content: string
  isStreaming: boolean
}) {
  const segments = useMemo(
    () => (content ? splitQuotedSelections(content) : []),
    [content],
  )
  if (!content) return null
  // 把消息体里 <quoted_selection ...>...</quoted_selection> 块抠出来，渲染成卡片；
  // 剩余文本走 Markdown。规避了纯文本里裸 XML 显丑的问题。
  const lastSeg = segments.length - 1
  return (
    <div className="space-y-2">
      {segments.map((seg, i) =>
        seg.kind === 'quote' ? (
          <QuotedSelectionCard key={i} {...seg} />
        ) : (
          <Markdown key={i} streaming={isStreaming && i === lastSeg}>
            {seg.text}
          </Markdown>
        ),
      )}
    </div>
  )
})

interface QuotedSegment {
  kind: 'quote'
  source?: string
  artifactId?: string
  filePath?: string
  text: string
}
interface PlainSegment {
  kind: 'plain'
  text: string
}
type Segment = QuotedSegment | PlainSegment

/** 把 <quoted_selection source=".." artifactId=".." filePath="..">...</quoted_selection> 块和普通文本切开。 */
function splitQuotedSelections(content: string): Segment[] {
  const re = /<quoted_selection([^>]*)>([\s\S]*?)<\/quoted_selection>/g
  const out: Segment[] = []
  let last = 0
  let m: RegExpExecArray | null
  while ((m = re.exec(content)) !== null) {
    if (m.index > last) {
      const before = content.slice(last, m.index).trim()
      if (before) out.push({ kind: 'plain', text: before })
    }
    const attrs = m[1] ?? ''
    out.push({
      kind: 'quote',
      source: extractAttr(attrs, 'source'),
      artifactId: extractAttr(attrs, 'artifactId'),
      filePath: extractAttr(attrs, 'filePath'),
      text: m[2].trim(),
    })
    last = m.index + m[0].length
  }
  if (last < content.length) {
    const tail = content.slice(last).trim()
    if (tail) out.push({ kind: 'plain', text: tail })
  }
  if (out.length === 0) out.push({ kind: 'plain', text: content })
  return out
}

function extractAttr(attrs: string, name: string): string | undefined {
  const m = new RegExp(`${name}\\s*=\\s*"([^"]*)"`).exec(attrs)
  return m?.[1]
}

function QuotedSelectionCard({ source, artifactId, filePath, text }: QuotedSegment) {
  const [expanded, setExpanded] = useState(false)
  const lines = text.split('\n')
  const collapsed = lines.length > 4
  return (
    <div className="overflow-hidden rounded-md border border-primary/30 bg-primary/5 text-xs">
      <div className="flex items-center gap-1.5 border-b border-primary/20 bg-primary/10 px-2.5 py-1 text-[11px]">
        <Sparkles className="size-3 text-primary" />
        <span className="font-medium text-primary">引用</span>
        {source && (
          <>
            <span className="text-muted-foreground">·</span>
            <span className="truncate text-muted-foreground">{source}</span>
          </>
        )}
        {(artifactId || filePath) && (
          <code className="ml-1 truncate font-mono text-[10px] text-muted-foreground/70">
            {artifactId ?? filePath}
          </code>
        )}
        {collapsed && (
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            className="ml-auto rounded px-1 text-[10px] text-muted-foreground hover:bg-accent hover:text-foreground"
          >
            {expanded ? '收起' : '展开'}
          </button>
        )}
      </div>
      <pre
        className={cn(
          'whitespace-pre-wrap break-words px-3 py-2 font-mono text-[11px] leading-relaxed text-foreground/90',
          !expanded && collapsed && 'line-clamp-3',
        )}
      >
        {text}
      </pre>
    </div>
  )
}

// ─── Code ──────────────────────────────────────────────
const CodePart = memo(function CodePart({
  language,
  content,
  isStreaming,
}: {
  language: string
  content: string
  isStreaming: boolean
}) {
  return <CodeBlock code={content} language={language} streaming={isStreaming} />
})

// ─── ArtifactRef ───────────────────────────────────────
const ArtifactRefPart = memo(function ArtifactRefPart({ artifactId }: { artifactId: string }) {
  const artifact = useAppStore((s) => s.artifacts[artifactId])
  const upsertArtifact = useAppStore((s) => s.upsertArtifact)
  const openPreview = useAppStore((s) => s.openArtifactPreview)
  const [status, setStatus] = useState<'loading' | 'deleted'>('loading')

  // Lazy load: store 里没有该 artifact 时，按需 fetch（404 即视为已删除）
  useEffect(() => {
    if (artifact) return
    let cancelled = false
    fetchArtifact(artifactId)
      .then((row) => {
        if (!cancelled) upsertArtifact(row)
      })
      .catch(() => {
        if (!cancelled) setStatus('deleted')
      })
    return () => {
      cancelled = true
    }
  }, [artifactId, artifact, upsertArtifact])

  if (status === 'deleted' && !artifact) {
    return (
      <div className="flex h-[52px] items-center gap-3 rounded-xl border border-dashed border-border/70 bg-muted/30 px-3">
        <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-muted">
          <XCircle className="size-4 text-muted-foreground" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium text-muted-foreground line-through">产物已删除</div>
          <div className="truncate font-mono text-[10px] text-muted-foreground">{artifactId}</div>
        </div>
      </div>
    )
  }

  if (!artifact) {
    return (
      <div className="flex h-[52px] items-center gap-2 rounded-xl border border-dashed border-border/70 px-3 text-xs text-muted-foreground">
        <Loader2 className="size-4 animate-spin" />
        <span>产物加载中…</span>
      </div>
    )
  }

  const isWebApp = artifact.type === 'web_app'

  return (
    <div
      role="button"
      tabIndex={0}
      onClick={() => openPreview(artifact.id)}
      onKeyDown={(event) => {
        if (event.target !== event.currentTarget) return
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault()
          openPreview(artifact.id)
        }
      }}
      className="flex h-[52px] w-full cursor-pointer items-center gap-3 rounded-xl border border-border/70 bg-card/70 px-3 transition-colors hover:bg-accent/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
    >
      <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-muted text-muted-foreground">
        <ArtifactIcon type={artifact.type} />
      </span>
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-medium">{artifact.title}</div>
        <div className="truncate text-xs text-muted-foreground">
          {artifact.type} · v{artifact.version} · 点击预览
        </div>
      </div>
      {isWebApp && (
        <div className="flex shrink-0 items-center gap-0.5">
          <IconAction
            title="打开预览 URL"
            onClick={(event) => {
              event.stopPropagation()
              openPreviewUrl(artifact.id)
            }}
          >
            <ExternalLink className="size-3.5" />
          </IconAction>
          <IconAction
            title="复制预览 URL"
            onClick={(event) => {
              event.stopPropagation()
              copyPreviewUrl(artifact.id)
            }}
          >
            <Copy className="size-3.5" />
          </IconAction>
        </div>
      )}
    </div>
  )
})

function ArtifactIcon({ type }: { type: string }) {
  if (type === 'image') return <ImageIcon className="size-4 shrink-0" />
  if (type === 'document') return <FileText className="size-4 shrink-0" />
  if (type === 'ppt') return <Presentation className="size-4 shrink-0" />
  if (type === 'project') return <FolderGit2 className="size-4 shrink-0" />
  return <Layers className="size-4 shrink-0" />
}

function DeployCandidatesPart({
  conversationId,
  candidates,
}: {
  conversationId: string
  candidates: Extract<MessagePart, { type: 'deploy_candidates' }>['candidates']
}) {
  const agents = useAppStore((s) => s.agents)
  const upsertMessage = useAppStore((s) => s.upsertMessage)
  const [deployingId, setDeployingId] = useState<string | null>(null)
  const [deployedId, setDeployedId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const deploy = async (artifactId: string) => {
    if (deployingId) return
    setDeployingId(artifactId)
    setError(null)
    try {
      const result = await deployConversationArtifact(conversationId, artifactId)
      upsertMessage(result.message)
      setDeployedId(artifactId)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setDeployingId(null)
    }
  }

  return (
    <div className="space-y-2 rounded-xl border border-border/70 bg-card/70 px-3 py-2.5">
      <div className="flex items-center gap-3">
        <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-muted text-muted-foreground">
          <Rocket className="size-4" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-medium">选择要部署的产物</div>
          <div className="text-xs text-muted-foreground">
            当前会话有 {candidates.length} 个网页产物
          </div>
        </div>
      </div>

      <div className="divide-y divide-border/60 overflow-hidden rounded-lg border border-border/60">
          {candidates.map((candidate) => {
            const agent = agents[candidate.createdByAgentId]
            const busy = deployingId === candidate.artifactId
            const deployed = deployedId === candidate.artifactId
            return (
              <div
                key={candidate.artifactId}
                className="flex items-center gap-3 px-3 py-2"
              >
                <div className="min-w-0 flex-1">
                  <div className="truncate text-sm font-medium">{candidate.title}</div>
                  <div className="truncate text-xs text-muted-foreground">
                    v{candidate.version} · {agent?.name ?? candidate.createdByAgentId} ·{' '}
                    {formatCompactDate(candidate.createdAt)}
                  </div>
                  <div className="truncate font-mono text-[10px] text-muted-foreground/70">
                    {candidate.artifactId}
                  </div>
                </div>
                <Button
                  type="button"
                  size="sm"
                  variant={deployed ? 'secondary' : 'outline'}
                  disabled={Boolean(deployingId) || deployed}
                  onClick={() => void deploy(candidate.artifactId)}
                  className="shrink-0"
                >
                  {busy ? (
                    <Loader2 className="mr-1.5 size-3.5 animate-spin" />
                  ) : (
                    <Rocket className="mr-1.5 size-3.5" />
                  )}
                  {deployed ? '已部署' : '部署'}
                </Button>
              </div>
            )
          })}
        </div>

        {error && (
          <div className="rounded-md border border-destructive/30 bg-destructive/5 px-2 py-1 text-xs text-destructive">
            {error}
          </div>
        )}
    </div>
  )
}

function DeployStatusPart({
  deployment,
}: {
  deployment: Extract<MessagePart, { type: 'deploy_status' }>['deployment']
}) {
  const ready = deployment.status === 'ready'
  const previewUrl = resolvePreviewUrl(deployment.previewPath)
  const isLocalStatic = deployment.deploymentType === 'local_static'
  const isExternalStatic = deployment.deploymentType === 'external_static'
  const fallbackPreviewPath = deployment.localPreviewPath
  const fallbackPreviewUrl = fallbackPreviewPath ? resolvePreviewUrl(fallbackPreviewPath) : null
  const actionPreviewPath = ready ? deployment.previewPath : fallbackPreviewPath
  const sourceLabel =
    deployment.sourceType === 'workspace'
      ? `工作区 ${deployment.workspacePath ?? '目录'}`
      : `v${deployment.version}`

  return (
    <div className="flex items-start gap-3 rounded-xl border border-border/70 bg-card/70 px-3 py-2">
      <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-muted">
        {ready ? (
          <Rocket className="size-4 text-muted-foreground" />
        ) : (
          <XCircle className="size-4 text-destructive" />
        )}
      </span>
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-medium">
          {ready
            ? isExternalStatic
              ? '外部静态发布已就绪'
              : isLocalStatic
                ? '本地静态发布已就绪'
                : '部署预览已就绪'
            : isExternalStatic
              ? '外部静态发布失败'
              : '部署预览失败'}
        </div>
        <div className="truncate text-xs text-muted-foreground">
          {deployment.title} · {sourceLabel}
          {(isLocalStatic || isExternalStatic) && ` · ${deployment.id}`}
        </div>
        {ready ? (
          <div className="mt-1 space-y-0.5">
            <div className="truncate font-mono text-[11px] text-primary">
              {previewUrl}
            </div>
            {fallbackPreviewUrl && fallbackPreviewUrl !== previewUrl && (
              <div className="truncate text-[11px] text-muted-foreground">
                本地回退：<span className="font-mono">{fallbackPreviewUrl}</span>
              </div>
            )}
          </div>
        ) : (
          <div className="mt-1 space-y-0.5">
            <div className="text-xs text-destructive">
              {deployment.error ?? 'Unknown deployment error'}
            </div>
            {fallbackPreviewUrl && (
              <div className="truncate text-[11px] text-muted-foreground">
                本地回退：<span className="font-mono">{fallbackPreviewUrl}</span>
              </div>
            )}
          </div>
        )}
      </div>
      {(ready || actionPreviewPath || deployment.sourceDownloadPath || deployment.containerDownloadPath) && (
        <div className="flex shrink-0 items-center gap-0.5">
          {actionPreviewPath && (
            <>
              <IconAction title={ready ? '打开预览 URL' : '打开本地回退预览'} onClick={() => openPath(actionPreviewPath)}>
                <ExternalLink className="size-3.5" />
              </IconAction>
              <IconAction title={ready ? '复制预览 URL' : '复制本地回退预览'} onClick={() => copyPath(actionPreviewPath)}>
                <Copy className="size-3.5" />
              </IconAction>
            </>
          )}
          {deployment.sourceDownloadPath && (
            <IconLinkAction title="下载源码包" href={deployment.sourceDownloadPath}>
              <Download className="size-3.5" />
            </IconLinkAction>
          )}
          {deployment.containerDownloadPath && (
            <IconLinkAction title="下载容器包" href={deployment.containerDownloadPath}>
              <Package className="size-3.5" />
            </IconLinkAction>
          )}
        </div>
      )}
    </div>
  )
}

function IconLinkAction({
  title,
  href,
  children,
}: {
  title: string
  href: string
  children: ReactNode
}) {
  return (
    <a
      href={href}
      title={title}
      download
      className="inline-flex size-7 items-center justify-center rounded-md text-muted-foreground transition hover:bg-background/80 hover:text-foreground"
    >
      {children}
    </a>
  )
}

function IconAction({
  title,
  onClick,
  children,
}: {
  title: string
  onClick: (event: MouseEvent<HTMLButtonElement>) => void
  children: ReactNode
}) {
  return (
    <button
      type="button"
      title={title}
      onClick={onClick}
      className="inline-flex size-7 items-center justify-center rounded-md text-muted-foreground transition hover:bg-background/80 hover:text-foreground"
    >
      {children}
    </button>
  )
}

function openPreviewUrl(artifactId: string): void {
  openPath(artifactPreviewPath(artifactId))
}

function copyPreviewUrl(artifactId: string): void {
  copyPath(artifactPreviewPath(artifactId))
}

function openPath(path: string): void {
  window.open(path, '_blank', 'noopener,noreferrer')
}

function copyPath(path: string): void {
  navigator.clipboard?.writeText(resolvePreviewUrl(path)).catch(() => {})
}

function resolvePreviewUrl(path: string): string {
  return new URL(path, window.location.origin).toString()
}

function formatCompactDate(ts: number): string {
  return new Date(ts).toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}
