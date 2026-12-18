import { findAgentHubToolName, getToolDisplayName } from '@/lib/tool-display'

export type ToolRunState = 'running' | 'success' | 'error'
export type ToolIconKey =
  | 'read' | 'write' | 'list' | 'search' | 'command' | 'artifact'
  | 'attachment' | 'agent' | 'message' | 'web' | 'tool'
export type ToolCategory = 'read' | 'write' | 'search' | 'command' | 'artifact' | 'agent' | 'other'

export interface ToolSummary {
  icon: ToolIconKey
  category: ToolCategory
  verb: string
  target?: string
  detail?: string
  /** verb + target，用于单行展示与无障碍标题 */
  text: string
}

interface Spec {
  icon: ToolIconKey
  category: ToolCategory
  running: string
  done: string
}

const BASH_PREVIEW_CHARS = 60

const SPECS = {
  read: { icon: 'read', category: 'read', running: '正在读取', done: '读取' },
  write: { icon: 'write', category: 'write', running: '正在写入', done: '写入' },
  edit: { icon: 'write', category: 'write', running: '正在编辑', done: '编辑' },
  list: { icon: 'list', category: 'read', running: '正在浏览', done: '浏览' },
  search: { icon: 'search', category: 'search', running: '正在搜索', done: '搜索' },
  command: { icon: 'command', category: 'command', running: '正在执行', done: '执行' },
  writeArtifact: { icon: 'artifact', category: 'artifact', running: '正在创建产物', done: '创建产物' },
  readArtifact: { icon: 'artifact', category: 'artifact', running: '正在读取产物', done: '读取产物' },
  deploy: { icon: 'artifact', category: 'artifact', running: '正在部署', done: '部署' },
  attachment: { icon: 'attachment', category: 'read', running: '正在读取附件', done: '读取附件' },
  agentOutput: { icon: 'agent', category: 'agent', running: '正在查看 Agent 输出', done: '查看 Agent 输出' },
  agentWait: { icon: 'agent', category: 'agent', running: '正在等待 Agent', done: '等待 Agent' },
  delegate: { icon: 'agent', category: 'agent', running: '正在委派', done: '委派' },
  send: { icon: 'message', category: 'agent', running: '正在联系', done: '已发送消息给' },
  web: { icon: 'web', category: 'read', running: '正在访问', done: '访问' },
} satisfies Record<string, Spec>

type SpecKey = keyof typeof SPECS

const AGENTHUB_SPEC: Record<string, SpecKey> = {
  fs_read: 'read',
  fs_write: 'write',
  fs_list: 'list',
  fs_glob: 'search',
  fs_grep: 'search',
  bash: 'command',
  write_artifact: 'writeArtifact',
  read_artifact: 'readArtifact',
  deploy_artifact: 'deploy',
  deploy_workspace: 'deploy',
  read_attachment: 'attachment',
  list_agent_runs: 'agentOutput',
  read_agent_output: 'agentOutput',
  wait_agent_run: 'agentWait',
  delegate_task: 'delegate',
  send_to_agent: 'send',
}

const EXTERNAL_SPEC: Record<string, SpecKey> = {
  read: 'read',
  write: 'write',
  edit: 'edit',
  multiedit: 'edit',
  glob: 'search',
  grep: 'search',
  ls: 'list',
  bash: 'command',
  webfetch: 'web',
  websearch: 'search',
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function firstString(args: unknown, keys: string[]): string | undefined {
  if (!isRecord(args)) return undefined
  for (const key of keys) {
    const value = args[key]
    if (typeof value === 'string' && value.trim()) return value.trim()
  }
  return undefined
}

function firstNumber(args: unknown, keys: string[]): number | undefined {
  if (!isRecord(args)) return undefined
  for (const key of keys) {
    const value = args[key]
    if (typeof value === 'number' && Number.isFinite(value)) return value
  }
  return undefined
}

function truncate(text: string, max: number): string {
  const single = text.replace(/\s+/g, ' ').trim()
  return single.length > max ? `${single.slice(0, max)}…` : single
}

function lineRange(args: unknown): string | undefined {
  const start = firstNumber(args, ['startLine', 'offset'])
  const end = firstNumber(args, ['endLine'])
  const limit = firstNumber(args, ['limit'])
  if (start !== undefined && end !== undefined) return `L${start}-${end}`
  if (start !== undefined && limit !== undefined) return `L${start}-${start + limit - 1}`
  if (start !== undefined) return `L${start}+`
  if (end !== undefined) return `L1-${end}`
  return undefined
}

function matchCount(result: unknown): number | undefined {
  if (Array.isArray(result)) return result.length
  if (!isRecord(result)) return undefined
  for (const key of ['matches', 'files', 'results', 'paths']) {
    const value = result[key]
    if (Array.isArray(value)) return value.length
  }
  for (const key of ['count', 'total', 'matchCount']) {
    const value = result[key]
    if (typeof value === 'number') return value
  }
  return undefined
}

function resolveSpecKey(toolName: string): SpecKey | null {
  const agentHub = findAgentHubToolName(toolName.trim().toLowerCase())
  if (agentHub) return AGENTHUB_SPEC[agentHub] ?? null
  return EXTERNAL_SPEC[toolName.trim().toLowerCase()] ?? null
}

function targetFor(key: SpecKey, toolName: string, args: unknown, result: unknown): string | undefined {
  const lower = toolName.trim().toLowerCase()
  switch (key) {
    case 'read':
    case 'write':
    case 'edit':
      return firstString(args, ['path', 'file_path', 'filePath'])
    case 'list':
      return firstString(args, ['path', 'file_path']) ?? '.'
    case 'search':
      if (lower === 'websearch') return firstString(args, ['query'])
      return firstString(args, ['pattern', 'query'])
    case 'command': {
      const command = firstString(args, ['command', 'cmd'])
      return command ? truncate(command, BASH_PREVIEW_CHARS) : undefined
    }
    case 'writeArtifact':
      return firstString(args, ['title'])
    case 'readArtifact':
      return (isRecord(result) && typeof result.title === 'string' ? result.title : undefined)
        ?? firstString(args, ['artifactId'])
    case 'deploy':
      return firstString(args, ['artifactId', 'path'])
    case 'attachment':
      return (isRecord(result) && typeof result.fileName === 'string' ? result.fileName : undefined)
        ?? firstString(args, ['fileName', 'attachmentId'])
    case 'delegate':
      return firstString(args, ['agentId', 'agentName'])
    case 'send':
      return firstString(args, ['agentName', 'agentId', 'to', 'agent'])
    case 'web':
      return firstString(args, ['url'])
    default:
      return undefined
  }
}

export function summarizeTool(input: {
  toolName: string
  args: unknown
  state: ToolRunState
  result?: unknown
  /** 把 agentId 解析为展示名（委派/发消息场景） */
  resolveAgentName?: (id: string) => string | undefined
}): ToolSummary {
  const { toolName, args, state, result, resolveAgentName } = input
  const key = resolveSpecKey(toolName)

  if (!key) {
    const verb = state === 'running' ? '正在调用' : '调用'
    const target = getToolDisplayName(toolName)
    return { icon: 'tool', category: 'other', verb, target, text: `${verb} ${target}` }
  }

  const spec: Spec = SPECS[key]
  const verb = state === 'running' ? spec.running : spec.done
  let target = targetFor(key, toolName, args, result)
  if ((key === 'send' || key === 'delegate') && target) target = resolveAgentName?.(target) ?? target

  let detail: string | undefined
  if (key === 'read' && state !== 'running') detail = lineRange(args)
  if (key === 'search' && state === 'success') {
    const count = matchCount(result)
    if (count !== undefined) detail = `命中 ${count} 条`
  }
  return { icon: spec.icon, category: spec.category, verb, target, detail, text: target ? `${verb} ${target}` : verb }
}

const CATEGORY_LABEL: Record<ToolCategory, string> = {
  read: '读取',
  write: '写入',
  search: '搜索',
  command: '命令',
  artifact: '产物',
  agent: '协作',
  other: '其他',
}

/** 连续工具组折叠头的分类计数，如「读取 3 · 搜索 1 · 命令 1」 */
export function describeToolGroup(categories: ToolCategory[]): string {
  const counts = new Map<ToolCategory, number>()
  for (const category of categories) counts.set(category, (counts.get(category) ?? 0) + 1)
  return Array.from(counts.entries())
    .map(([category, n]) => `${CATEGORY_LABEL[category]} ${n}`)
    .join(' · ')
}

/** 秒数 → m:ss，用于思考与工具的实时计时 */
export function formatElapsed(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds))
  const minutes = Math.floor(safe / 60)
  const seconds = safe % 60
  return `${minutes}:${seconds.toString().padStart(2, '0')}`
}

/** 秒数 → 6s / 2m05s，用于「已思考 6s」这类完成态摘要 */
export function formatDurationShort(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds))
  if (safe < 60) return `${safe}s`
  return `${Math.floor(safe / 60)}m${(safe % 60).toString().padStart(2, '0')}s`
}
