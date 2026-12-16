import type { ModelProvider } from './types'

export type AgentBuilderAdapter = 'custom' | 'claude-code' | 'codex'
export type AgentBuilderProvider = ModelProvider

export const AGENT_BUILDER_PROVIDER_DEFAULTS: Record<
  AgentBuilderProvider,
  { label: string; defaultModel: string }
> = {
  deepseek: { label: 'DeepSeek', defaultModel: 'deepseek-v4-flash' },
  anthropic: { label: 'Anthropic', defaultModel: 'claude-opus-4-7' },
  openai: { label: 'OpenAI', defaultModel: 'gpt-4o' },
  'volcano-ark': { label: '火山方舟 (豆包)', defaultModel: 'doubao-seed-2-0-lite-260428' },
  'openai-compatible': { label: 'OpenAI-compatible', defaultModel: '' },
}

export const CLAUDE_CODE_DEFAULT_MODEL = 'claude-opus-4-7'
export const CODEX_DEFAULT_MODEL = 'gpt-5-codex'

export const AVAILABLE_AGENT_TOOLS = [
  'write_artifact',
  'deploy_artifact',
  'deploy_workspace',
  'read_artifact',
  'send_to_agent',
  'list_agent_runs',
  'read_agent_output',
  'wait_agent_run',
  'read_attachment',
  'ask_user',
  'fs_list',
  'fs_read',
  'fs_glob',
  'fs_grep',
  'fs_write',
  'bash',
  'list_background_tasks',
  'cancel_background_task',
] as const

export type AgentToolName = (typeof AVAILABLE_AGENT_TOOLS)[number]
export type AgentToolPresetId = 'all-purpose' | 'local-code' | 'artifact' | 'review'

export interface AgentToolPreset {
  id: AgentToolPresetId
  label: string
  desc: string
  tools: readonly AgentToolName[]
}

export const AGENT_TOOL_PRESETS: readonly AgentToolPreset[] = [
  {
    id: 'all-purpose',
    label: '全栈通用',
    desc: '本地代码 + artifact 交付',
    tools: AVAILABLE_AGENT_TOOLS,
  },
  {
    id: 'local-code',
    label: '本地代码',
    desc: '读写 workspace 并运行命令',
    tools: ['deploy_workspace', 'read_artifact', 'read_attachment', 'ask_user', 'fs_list', 'fs_read', 'fs_glob', 'fs_grep', 'fs_write', 'bash', 'list_background_tasks', 'cancel_background_task'],
  },
  {
    id: 'artifact',
    label: '产物交付',
    desc: '网页、文档、原型卡片',
    tools: ['write_artifact', 'deploy_artifact', 'deploy_workspace', 'read_artifact', 'read_attachment', 'ask_user'],
  },
  {
    id: 'review',
    label: '审查验证',
    desc: '读取产物/文件并跑检查',
    tools: ['read_artifact', 'read_attachment', 'ask_user', 'fs_list', 'fs_read', 'fs_glob', 'fs_grep', 'bash', 'list_background_tasks', 'cancel_background_task'],
  },
]

export const DEFAULT_CUSTOM_AGENT_TOOLS = AGENT_TOOL_PRESETS[0].tools

export const AGENT_TOOL_META: Record<AgentToolName, { label: string; desc: string }> = {
  write_artifact: { label: '创建产物', desc: '生成可预览的代码 / 网页 / 文档 / PPT，支持多版本迭代' },
  deploy_artifact: { label: '部署网页', desc: '把网页产物发布为本地静态站点，生成预览链接与下载包' },
  deploy_workspace: { label: '部署目录', desc: '把工作区内 dist/build/out 等静态目录生成预览链接与下载包' },
  send_to_agent: { label: '向 Agent 发消息', desc: '追问子任务，或向其他运行发送消息和纠偏指令' },
  list_agent_runs: { label: '查找 Agent 运行记录', desc: '按会话、成员或状态查找运行记录与预览' },
  read_agent_output: { label: '读取 Agent 输出', desc: '读取摘要、消息或活动，默认允许跨本地会话读取' },
  wait_agent_run: { label: '等待 Agent', desc: '等待指定运行完成或提交结构化输出' },
  read_artifact: { label: '读取产物', desc: '查看会话中已有产物的完整内容，便于在其基础上继续改' },
  read_attachment: { label: '读取附件', desc: '读取用户上传的文本 / 文件附件内容' },
  ask_user: { label: '结构化提问', desc: '让用户在明确选项中选择，用于范围、风格、平台等关键澄清' },
  fs_list: { label: '列出文件', desc: '列出工作区内的目录和文件，用于安全探索项目结构' },
  fs_read: { label: '读取文件', desc: '读取工作区内的文件（源码 / 配置等），仅限沙箱目录' },
  fs_glob: { label: '按模式找文件', desc: '在工作区中按相对路径模式查找文件' },
  fs_grep: { label: '搜索文件内容', desc: '按文字或正则表达式搜索并返回匹配行' },
  fs_write: { label: '写入文件', desc: '在工作区内新建 / 修改文件；review 模式下需用户批准' },
  bash: { label: '执行命令', desc: '在工作区内运行命令行；受命令黑名单与沙箱目录约束' },
  list_background_tasks: { label: '查看后台任务', desc: '查看本会话后台命令与任务状态' },
  cancel_background_task: { label: '取消后台任务', desc: '独立取消本会话的后台任务' },
}

export interface AgentDraftAssumption {
  label: string
  detail: string
}

export interface AgentToolPermissionSummary {
  toolName: AgentToolName
  label: string
  desc: string
}

export interface AgentConfigDraft {
  name: string
  avatar: string
  description: string
  capabilities: string[]
  systemPrompt: string
  adapterName: AgentBuilderAdapter
  modelProvider?: AgentBuilderProvider
  modelId?: string
  toolNames: AgentToolName[]
  supportsVision: boolean
  rationale: string[]
  assumptions: AgentDraftAssumption[]
  toolPermissionSummaries: AgentToolPermissionSummary[]
}

export interface AgentDraftRequest {
  intent: string
  followUp?: string
}

export interface AgentDraftResponse {
  draft: AgentConfigDraft
}

export function normalizeAgentToolNames(toolNames: readonly string[]): AgentToolName[] {
  const allowed = new Set<string>(AVAILABLE_AGENT_TOOLS)
  const seen = new Set<string>()
  const normalized: AgentToolName[] = []

  for (const toolName of toolNames) {
    if (!allowed.has(toolName) || seen.has(toolName)) continue
    seen.add(toolName)
    normalized.push(toolName as AgentToolName)
  }

  return normalized
}

export function getAgentToolPreset(presetId: AgentToolPresetId): AgentToolPreset {
  return AGENT_TOOL_PRESETS.find((preset) => preset.id === presetId) ?? AGENT_TOOL_PRESETS[0]
}

export function buildToolPermissionSummaries(
  toolNames: readonly string[],
): AgentToolPermissionSummary[] {
  return normalizeAgentToolNames(toolNames).map((toolName) => ({
    toolName,
    ...AGENT_TOOL_META[toolName],
  }))
}

export function inferAgentToolPreset(intent: string, followUp?: string): AgentToolPresetId {
  const text = `${intent}\n${followUp ?? ''}`.toLowerCase()
  const wantsToWrite =
    /写|实现|开发|生成|创建|搭建|部署|build|implement|create|write|ship/.test(text) ||
    /修改(?!建议)/.test(text)
  const wantsReview = /审查|评审|检查|验证|验收|风险|review|audit|inspect|validate|verify/.test(text)
  if (wantsReview && !wantsToWrite) return 'review'

  if (
    /代码|源码|仓库|本地|文件|命令|终端|测试|修复|重构|调试|workspace|repo|repository|code|cli|bash|test|lint|debug|refactor/.test(
      text,
    )
  ) {
    return 'local-code'
  }

  if (
    /产物|网页|页面|原型|文档|报告|幻灯片|演示|图示|图表|设计稿|ppt|slides|presentation|website|document|diagram|mermaid|prototype/.test(
      text,
    )
  ) {
    return 'artifact'
  }

  return 'all-purpose'
}
