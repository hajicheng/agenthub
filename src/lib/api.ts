import { z } from 'zod'

import type {
  AgentRow,
  AgentRunRow,
  AppSettingsRow,
  BotMemoryGrant,
  BotProfile,
  BotRecord,
  ArtifactRow,
  AttachmentRow,
  ConversationRuntimeOverrides,
  ConversationWithMeta,
  ContextSummaryRow,
  MessageRow,
} from '@/db/schema'
import type {
  AskUserAnswer,
  ApprovalMode,
  BackgroundTaskRecord,
  LiveToolOutput,
  DeployCandidateRecord,
  DeployStatusRecord,
  GuardrailsConfig,
  PendingBashCommand,
  PendingDispatchPlan,
  PendingQuestion,
  PendingWrite,
  PendingToolApproval,
  RunInputMode,
  QueuedRunInput,
  ToolApprovalGrant,
} from '@/shared/types'
import type { AgentConfigDraft, AgentDraftRequest } from '@/shared/agent-builder-config'

export interface ArtifactListItem {
  id: string
  conversationId: string
  conversationTitle: string | null
  type: string
  title: string
  version: number
  parentArtifactId: string | null
  createdByAgentId: string
  createdAt: number
}

async function json<T>(req: Promise<Response> | Response): Promise<T> {
  const res = await req
  if (!res.ok) {
    const body = await res.text()
    throw new Error(`HTTP ${res.status}: ${body || res.statusText}`)
  }
  return res.json() as Promise<T>
}

// ─── Agents ─────────────────────────────────────
export async function fetchAgents(): Promise<AgentRow[]> {
  const { agents } = await json<{ agents: AgentRow[] }>(fetch('/api/agents', { cache: 'no-store' }))
  return agents
}

export interface CreateAgentBody {
  name: string
  avatar: string
  description: string
  capabilities: string[]
  systemPrompt: string
  /** 默认 'custom'。SDK adapter 使用各自内置工具集 */
  adapterName?: 'custom' | 'claude-code' | 'codex'
  /** custom: required；SDK adapter: 忽略 */
  modelProvider?: 'anthropic' | 'openai' | 'deepseek' | 'volcano-ark' | 'openai-compatible'
  /** custom: required；SDK adapter: 可选，默认 SDK 默认模型 */
  modelId?: string
  toolNames: string[]
  supportsVision?: boolean
  apiKey?: string
  /** 自定义 API base URL。Claude/Codex 对 endpoint 协议兼容性要求不同；空走默认 */
  apiBaseUrl?: string
}

export async function createAgent(body: CreateAgentBody): Promise<AgentRow> {
  const { agent } = await json<{ agent: AgentRow }>(
    fetch('/api/agents', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  )
  return agent
}

export async function createAgentDraft(body: AgentDraftRequest): Promise<AgentConfigDraft> {
  const { draft } = await json<{ draft: AgentConfigDraft }>(
    fetch('/api/agents/draft', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  )
  return draft
}

export type UpdateAgentBody = Partial<
  Omit<CreateAgentBody, 'avatar' | 'apiKey' | 'apiBaseUrl' | 'modelId'>
> & {
  // SDK adapter 可用 null 清空，表示走 SDK 默认模型；custom 仍必须有非空 modelId
  modelId?: string | null
  // 显式 null 表示清除自定义 key；undefined 表示不改
  apiKey?: string | null
  // 同上
  apiBaseUrl?: string | null
}

export async function updateAgent(agentId: string, patch: UpdateAgentBody): Promise<AgentRow> {
  const { agent } = await json<{ agent: AgentRow }>(
    fetch(`/api/agents/${agentId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    }),
  )
  return agent
}

export async function deleteAgent(agentId: string): Promise<void> {
  await json<{ ok: true }>(fetch(`/api/agents/${agentId}`, { method: 'DELETE' }))
}

// ─── Conversations ──────────────────────────────
export async function fetchConversations(): Promise<ConversationWithMeta[]> {
  const { conversations } = await json<{ conversations: ConversationWithMeta[] }>(
    fetch('/api/conversations', { cache: 'no-store' }),
  )
  return conversations
}

export type CreateConversationBody = {
  isBot?: boolean
  botProfile?: BotProfile
  botLaunch?: { modelId?: string; reasoningEffort?: string; approvalMode: ApprovalMode }
  workflowRevision?: number
  title?: string
  boundPath?: string
} & (
  | { mode: 'single' | 'group'; agentIds: string[]; workflowId?: string | null }
  | { workflowId: string; mode?: never; agentIds?: never }
)

export async function createBotGroup(body: { title: string; botIds: string[]; defaultBotId: string | null }) {
  const { conversation } = await json<{ conversation: ConversationWithMeta }>(
    fetch('/api/conversations/bot-groups', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    }),
  )
  return conversation
}

// ─── Standalone Bots & Memory ───────────────────
const botChatSummarySchema = z.object({
  conversationId: z.string(),
  title: z.string(),
  isPrimary: z.boolean(),
  archived: z.boolean(),
  workspaceMode: z.enum(['sandbox', 'local']),
  workspaceBoundPath: z.string().nullable(),
  createdAt: z.number(),
  updatedAt: z.number(),
})

const botMemoryGrantSchema = z.object({
  botId: z.string(),
  scopeKind: z.enum(['group_chat', 'workflow_node']),
  scopeId: z.string(),
  nodeId: z.string(),
  scopeLabel: z.string().optional(),
  createdAt: z.number(),
  updatedAt: z.number(),
})

const botImpactRefSchema = z.object({
  id: z.string(),
  name: z.string(),
  nodeIds: z.array(z.string()).optional(),
})

const botRecordSchema = z.object({
  id: z.string(),
  name: z.string(),
  avatar: z.string(),
  purpose: z.string(),
  sourceKind: z.enum(['agent', 'workflow']),
  agentId: z.string().nullable(),
  workflowId: z.string().nullable(),
  modelId: z.string().nullable(),
  reasoningEffort: z.string().nullable(),
  memoryEnabled: z.boolean(),
  revision: z.number().int(),
  soulHash: z.string(),
  memoryHash: z.string(),
  state: z.enum(['pending', 'active', 'archived', 'corrupted']),
  primaryConversationId: z.string().nullable(),
  chats: z.array(botChatSummarySchema),
  impacts: z.object({
    groups: z.array(botImpactRefSchema),
    workflows: z.array(botImpactRefSchema),
  }).optional(),
  memoryGrants: z.array(botMemoryGrantSchema).optional(),
  createdAt: z.number(),
  updatedAt: z.number(),
})

const botFileSchema = z.object({
  botId: z.string(),
  kind: z.enum(['soul', 'memory']),
  content: z.string(),
  hash: z.string(),
  revision: z.number().int(),
  entries: z.array(z.string()).optional(),
})

export type BotFilePayload = z.infer<typeof botFileSchema>

export class BotConflictError extends Error {
  currentRevision: number
  currentContent?: string
  constructor(message: string, currentRevision: number, currentContent?: string) {
    super(message)
    this.name = 'BotConflictError'
    this.currentRevision = currentRevision
    this.currentContent = currentContent
  }
}

async function parseBotResponse<T>(res: Response, schema: z.ZodType<T>): Promise<T> {
  const raw = await res.json().catch(() => null)
  if (!res.ok) {
    const errObj = z.object({
      error: z.string().optional(),
      detail: z.string().optional(),
      currentRevision: z.number().int().optional(),
      currentContent: z.string().optional(),
    }).safeParse(raw)
    const msg = (errObj.success && (errObj.data.error || errObj.data.detail)) || `HTTP ${res.status}`
    if (res.status === 409 && errObj.success && errObj.data.currentRevision !== undefined) {
      throw new BotConflictError(msg, errObj.data.currentRevision, errObj.data.currentContent)
    }
    throw new Error(msg)
  }
  return schema.parse(raw)
}

export async function fetchBots(): Promise<BotRecord[]> {
  const res = await fetch('/api/bots', { cache: 'no-store' })
  return parseBotResponse(res, z.object({ bots: z.array(botRecordSchema) })).then((d) => d.bots)
}

export async function fetchBot(botId: string): Promise<BotRecord> {
  const res = await fetch(`/api/bots/${encodeURIComponent(botId)}`, { cache: 'no-store' })
  return parseBotResponse(res, z.object({ bot: botRecordSchema })).then((d) => d.bot)
}

export interface CreateBotBody {
  name: string
  avatar?: string
  purpose?: string
  agentId?: string
  workflowId?: string
  workflowRevision?: number
  modelId?: string
  reasoningEffort?: string
  approvalMode?: ApprovalMode
  boundPath?: string
}

export async function createBot(body: CreateBotBody): Promise<{
  bot: BotRecord
  conversation: ConversationWithMeta
  botId: string
  primaryConversationId: string
}> {
  const res = await fetch('/api/bots', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  return parseBotResponse(
    res,
    z.object({
      bot: botRecordSchema,
      conversation: z.custom<ConversationWithMeta>(),
      botId: z.string(),
      primaryConversationId: z.string(),
    }),
  )
}

export interface UpdateBotBody {
  agentId?: string
  expectedRevision: number
  name?: string
  avatar?: string
  modelId?: string | null
  reasoningEffort?: string | null
  memoryEnabled?: boolean
  state?: 'active' | 'archived'
}

export async function updateBot(botId: string, body: UpdateBotBody): Promise<BotRecord> {
  const res = await fetch(`/api/bots/${encodeURIComponent(botId)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  return parseBotResponse(res, z.object({ bot: botRecordSchema })).then((d) => d.bot)
}

export async function createBotChat(
  botId: string,
  body: { title?: string; boundPath?: string; approvalMode?: ApprovalMode } = {},
): Promise<ConversationWithMeta> {
  const res = await fetch(`/api/bots/${encodeURIComponent(botId)}/chats`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  return parseBotResponse(res, z.object({ conversation: z.custom<ConversationWithMeta>() })).then((d) => d.conversation)
}

export async function fetchBotFile(botId: string, kind: 'soul' | 'memory'): Promise<BotFilePayload> {
  const res = await fetch(`/api/bots/${encodeURIComponent(botId)}/${kind}`, { cache: 'no-store' })
  return parseBotResponse(res, botFileSchema)
}

export async function updateBotFile(
  botId: string,
  kind: 'soul' | 'memory',
  body: { expectedRevision: number; content: string },
): Promise<BotFilePayload> {
  const res = await fetch(`/api/bots/${encodeURIComponent(botId)}/${kind}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  return parseBotResponse(res, botFileSchema)
}

export async function updateBotMemoryGrant(
  botId: string,
  body: { scopeKind: 'group_chat' | 'workflow_node'; scopeId: string; nodeId?: string; allowed: boolean },
): Promise<{ allowed: boolean; grants: BotMemoryGrant[] }> {
  const res = await fetch(`/api/bots/${encodeURIComponent(botId)}/memory-grants`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ nodeId: '', ...body }),
  })
  return parseBotResponse(res, z.object({ allowed: z.boolean(), grants: z.array(botMemoryGrantSchema) }))
}

export async function fetchScopeMemoryGrants(
  scopeKind: 'group_chat' | 'workflow_node',
  scopeId: string,
  nodeId = '',
): Promise<BotMemoryGrant[]> {
  const params = new URLSearchParams({ scopeKind, scopeId, nodeId })
  const res = await fetch(`/api/bots/memory-grants?${params.toString()}`, { cache: 'no-store' })
  return parseBotResponse(res, z.object({ grants: z.array(botMemoryGrantSchema) })).then((d) => d.grants)
}

export async function updateBotGroupSettings(
  groupId: string,
  body: { defaultBotId: string | null },
): Promise<ConversationWithMeta> {
  const res = await fetch(`/api/bots/groups/${encodeURIComponent(groupId)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  return parseBotResponse(res, z.object({ conversation: z.custom<ConversationWithMeta>() })).then((d) => d.conversation)
}

export async function createConversation(body: CreateConversationBody): Promise<ConversationWithMeta> {
  const { conversation } = await json<{ conversation: ConversationWithMeta }>(
    fetch('/api/conversations', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  )
  return conversation
}

export async function switchConversationWorkspace(id: string, boundPath: string | null, confirmed: boolean) {
  const response = await fetch(`/api/conversations/${encodeURIComponent(id)}/workspace`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ boundPath, confirmed }),
  })
  if (!response.ok) {
    const body = z.object({ error: z.string() }).safeParse(await response.json())
    throw new Error(body.success ? body.data.error : '切换工作目录失败')
  }
  return (await json<{ conversation: ConversationWithMeta }>(response)).conversation
}

export async function deleteConversation(conversationId: string): Promise<void> {
  await json<{ ok: true }>(
    fetch(`/api/conversations/${conversationId}`, { method: 'DELETE' }),
  )
}

export async function addAgentsToConversation(
  conversationId: string,
  addAgentIds: string[],
): Promise<ConversationWithMeta> {
  const { conversation } = await json<{ conversation: ConversationWithMeta }>(
    fetch(`/api/conversations/${conversationId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ addAgentIds }),
    }),
  )
  return conversation
}

export async function renameConversation(
  conversationId: string,
  title: string,
): Promise<ConversationWithMeta> {
  const { conversation } = await json<{ conversation: ConversationWithMeta }>(
    fetch(`/api/conversations/${conversationId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title }),
    }),
  )
  return conversation
}

export async function togglePinConversation(conversationId: string): Promise<ConversationWithMeta> {
  const { conversation } = await json<{ conversation: ConversationWithMeta }>(
    fetch(`/api/conversations/${conversationId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ togglePin: true }),
    }),
  )
  return conversation
}

export async function toggleArchiveConversation(
  conversationId: string,
): Promise<ConversationWithMeta> {
  const { conversation } = await json<{ conversation: ConversationWithMeta }>(
    fetch(`/api/conversations/${conversationId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ toggleArchive: true }),
    }),
  )
  return conversation
}

export async function updateRunPolicy(
  conversationId: string,
  patch: { approvalMode?: ApprovalMode; runTokenBudget?: number | null },
): Promise<ConversationWithMeta> {
  const { conversation } = await json<{ conversation: ConversationWithMeta }>(
    fetch(`/api/conversations/${conversationId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    }),
  )
  return conversation
}

export async function switchBotChatAgent(conversationId: string, agentId: string): Promise<ConversationWithMeta> {
  const res = await fetch(`/api/conversations/${encodeURIComponent(conversationId)}/bot-agent`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ agentId }),
  })
  if (!res.ok) {
    const body = await res.json().catch(() => null)
    throw new Error(body?.error || '切换智能体失败')
  }
  return (await res.json()).conversation
}

export async function updateConversationRuntimeOverrides(
  conversationId: string,
  runtimeOverrides: ConversationRuntimeOverrides,
): Promise<ConversationWithMeta> {
  const { conversation } = await json<{ conversation: ConversationWithMeta }>(
    fetch(`/api/conversations/${conversationId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ runtimeOverrides }),
    }),
  )
  return conversation
}

export interface RuntimeSnapshot {
  runs: AgentRunRow[]
  items: QueuedRunInput[]
  approvals: PendingToolApproval[]
  backgroundTasks?: BackgroundTaskRecord[]
  toolOutputs?: Record<string, LiveToolOutput>
}

function runtimeRequest<T>(path: string, method = 'GET', data?: object): Promise<T> {
  return json<T>(fetch(path, {
    method,
    headers: data ? { 'Content-Type': 'application/json' } : undefined,
    body: data ? JSON.stringify(data) : undefined,
    cache: 'no-store',
  }))
}

export function fetchRuntimeSnapshot(conversationId: string): Promise<RuntimeSnapshot> {
  return runtimeRequest(`/api/conversations/${conversationId}/runs`)
}

type RunInputResult =
  | { action: 'queued'; item: QueuedRunInput }
  | { action: 'interrupted'; message: MessageRow; runId: string }

export function queueRunInput(conversationId: string, runId: string, body: {
  mode: RunInputMode; content: string; attachmentIds: string[]; requestId: string
}): Promise<RunInputResult> {
  return runtimeRequest(`/api/conversations/${conversationId}/runs/${runId}/queue`, 'POST', body)
}

export function updateQueueItem(item: QueuedRunInput, body: {
  action?: 'cancel' | 'return' | 'up' | 'down'; content?: string; beforeId?: string
}): Promise<{ items: QueuedRunInput[] }> {
  return runtimeRequest(`/api/conversations/${item.conversationId}/runs/${item.runId}/queue/${item.id}`, 'PATCH', body)
}

export function resumeRun(conversationId: string, runId: string): Promise<{ ok: true }> {
  return runtimeRequest(`/api/conversations/${conversationId}/runs/${runId}/resume`, 'POST')
}

export function resolveToolApproval(approval: PendingToolApproval, body: {
  action: 'approve' | 'reject'; editedArgs?: Record<string, unknown>; rememberScope?: 'exact'; reason?: string
}): Promise<{ ok: true }> {
  return runtimeRequest(`/api/conversations/${approval.conversationId}/pending-approvals/${approval.id}`, 'POST', body)
}

export async function fetchToolGrants(conversationId: string): Promise<ToolApprovalGrant[]> {
  const { grants } = await runtimeRequest<{ grants: ToolApprovalGrant[] }>(`/api/conversations/${conversationId}/approval-grants`)
  return grants
}

export function revokeToolGrant(conversationId: string, grantId: string): Promise<{ ok: true }> {
  return runtimeRequest(`/api/conversations/${conversationId}/approval-grants/${grantId}`, 'DELETE')
}

// ─── Pending writes (fs_write review mode) ─────
export async function fetchPendingWrites(conversationId: string): Promise<PendingWrite[]> {
  const { pendingWrites } = await json<{ pendingWrites: PendingWrite[] }>(
    fetch(`/api/conversations/${conversationId}/pending-writes`),
  )
  return pendingWrites
}

export async function approvePendingWrite(
  conversationId: string,
  pendingId: string,
): Promise<void> {
  await json<{ ok: true }>(
    fetch(`/api/conversations/${conversationId}/pending-writes/${pendingId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'approve' }),
    }),
  )
}

export async function rejectPendingWrite(
  conversationId: string,
  pendingId: string,
): Promise<void> {
  await json<{ ok: true }>(
    fetch(`/api/conversations/${conversationId}/pending-writes/${pendingId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'reject' }),
    }),
  )
}

// ─── Pending bash commands ─────
export async function fetchPendingBashCommands(
  conversationId: string,
): Promise<PendingBashCommand[]> {
  const { pendingCommands } = await json<{ pendingCommands: PendingBashCommand[] }>(
    fetch(`/api/conversations/${conversationId}/pending-bash-commands`),
  )
  return pendingCommands
}

export async function approvePendingBashCommand(
  conversationId: string,
  pendingId: string,
): Promise<void> {
  await json<{ ok: true }>(
    fetch(`/api/conversations/${conversationId}/pending-bash-commands/${pendingId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'approve' }),
    }),
  )
}

export async function rejectPendingBashCommand(
  conversationId: string,
  pendingId: string,
): Promise<void> {
  await json<{ ok: true }>(
    fetch(`/api/conversations/${conversationId}/pending-bash-commands/${pendingId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'reject' }),
    }),
  )
}

// ─── Pending questions (ask_user) ───────────────
export async function fetchPendingQuestions(conversationId: string): Promise<PendingQuestion[]> {
  const { pendingQuestions } = await json<{ pendingQuestions: PendingQuestion[] }>(
    fetch(`/api/conversations/${conversationId}/pending-questions`),
  )
  return pendingQuestions
}

export async function submitQuestionAnswers(
  conversationId: string,
  questionId: string,
  answers: Record<string, AskUserAnswer>,
): Promise<void> {
  await json<{ ok: true }>(
    fetch(`/api/conversations/${conversationId}/pending-questions/${questionId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answers }),
    }),
  )
}

// ─── Messages ───────────────────────────────────
// ─── Pending dispatch plans (Orchestrator plan review) ───
export async function fetchPendingDispatchPlans(
  conversationId: string,
): Promise<PendingDispatchPlan[]> {
  const { pendingDispatchPlans } = await json<{ pendingDispatchPlans: PendingDispatchPlan[] }>(
    fetch(`/api/conversations/${conversationId}/pending-dispatch-plans`),
  )
  return pendingDispatchPlans
}

export async function approvePendingDispatchPlan(
  conversationId: string,
  planId: string,
): Promise<void> {
  await json<{ ok: true }>(
    fetch(`/api/conversations/${conversationId}/pending-dispatch-plans/${planId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'approve' }),
    }),
  )
}

export async function reviseDispatchPlan(
  conversationId: string,
  planId: string,
  feedback: string,
): Promise<void> {
  await json<{ ok: true }>(
    fetch(`/api/conversations/${conversationId}/pending-dispatch-plans/${planId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'revise', feedback }),
    }),
  )
}

export async function rejectPendingDispatchPlan(
  conversationId: string,
  planId: string,
): Promise<void> {
  await json<{ ok: true }>(
    fetch(`/api/conversations/${conversationId}/pending-dispatch-plans/${planId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'reject' }),
    }),
  )
}

export async function fetchMessages(conversationId: string): Promise<MessageRow[]> {
  const { messages } = await fetchMessagesSnapshot(conversationId)
  return messages
}

/** eventId 是快照对应的 SSE 事件游标，断线 resync 时用来丢弃快照已包含的事件。 */
export async function fetchMessagesSnapshot(
  conversationId: string,
): Promise<{ messages: MessageRow[]; eventId: string; runtime?: RuntimeSnapshot }> {
  return json<{ messages: MessageRow[]; eventId: string; runtime?: RuntimeSnapshot }>(
    fetch(`/api/conversations/${conversationId}/messages`),
  )
}

// ─── Search ──────────────────────────────────────
export interface SearchApiResult {
  hits: Array<{
    messageId: string
    conversationId: string
    conversationTitle: string
    role: 'user' | 'agent' | 'system'
    agentId: string | null
    agentName: string | null
    agentAvatar: string | null
    createdAt: number
    snippetHtml: string
  }>
  total: number
  tookMs: number
}

export async function searchMessagesApi(
  query: string,
  opts: { fallback?: 'like'; conversationId?: string; role?: 'user' | 'agent' } = {},
): Promise<SearchApiResult> {
  const params = new URLSearchParams({ q: query })
  if (opts.fallback) params.set('fallback', opts.fallback)
  if (opts.conversationId) params.set('conversationId', opts.conversationId)
  if (opts.role) params.set('role', opts.role)
  const { data } = await json<{ ok: true; data: SearchApiResult }>(
    fetch(`/api/search?${params}`),
  )
  return data
}

export interface ClearConversationHistoryResult {
  conversation: ConversationWithMeta
  deletedMessageCount: number
  deletedRunCount: number
  deletedSummaryCount: number
}

export async function clearConversationHistory(
  conversationId: string,
): Promise<ClearConversationHistoryResult> {
  return json<ClearConversationHistoryResult>(
    fetch(`/api/conversations/${conversationId}/messages`, { method: 'DELETE' }),
  )
}

export type MessageDispatchMode = 'workflow' | 'chat'

export interface SendMessageBody {
  dispatchMode?: MessageDispatchMode
  mentionedAgentIds?: string[]
  content: string
  parentMessageId?: string
  attachmentIds?: string[]
}

export interface SendMessageResult {
  messageId: string
  runIds: string[]
  messages?: MessageRow[]
  workflow?: { kind: string; workflowId?: string; runId: string | null; message: MessageRow }
  deploy?: DeployConversationResult
}

export class MessageConflictError extends Error {}

export async function sendMessage(
  conversationId: string,
  body: SendMessageBody,
): Promise<SendMessageResult> {
  const response = await fetch(`/api/conversations/${conversationId}/messages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (response.status === 409) {
    const { error } = z.object({ error: z.string() }).parse(await response.json())
    throw new MessageConflictError(error)
  }
  return json<SendMessageResult>(response)
}

export type DeployConversationResult =
  | {
      kind: 'no_candidates'
      candidates: []
      message: MessageRow
    }
  | {
      kind: 'candidate_selection'
      candidates: DeployCandidateRecord[]
      message: MessageRow
    }
  | {
      kind: 'deployed'
      deployment: DeployStatusRecord
      message: MessageRow
    }

export async function fetchDeployCandidates(
  conversationId: string,
): Promise<DeployCandidateRecord[]> {
  const { candidates } = await json<{ candidates: DeployCandidateRecord[] }>(
    fetch(`/api/conversations/${conversationId}/deploy`),
  )
  return candidates
}

export async function deployConversationArtifact(
  conversationId: string,
  artifactId?: string,
): Promise<DeployConversationResult> {
  return json<DeployConversationResult>(
    fetch(`/api/conversations/${conversationId}/deploy`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(artifactId ? { artifactId } : {}),
    }),
  )
}

// ─── Runs ───────────────────────────────────────
export interface CompactConversationResult {
  summary: ContextSummaryRow
  message: MessageRow
}

export async function compactConversation(
  conversationId: string,
): Promise<CompactConversationResult> {
  return json<CompactConversationResult>(
    fetch(`/api/conversations/${conversationId}/compact`, { method: 'POST' }),
  )
}

export async function abortRun(runId: string, action: 'abort' | 'pause' | 'rollback' = 'abort'): Promise<void> {
  const response = await fetch(`/api/runs/${runId}/abort`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action }),
  })
  if (response.status === 404 || response.status === 409) return
  await json(Promise.resolve(response))
}

export interface ToolLog { callId: string; content: string; truncated: boolean; size: number }

export function fetchToolLog(conversationId: string, callId: string): Promise<ToolLog> {
  return runtimeRequest(`/api/conversations/${conversationId}/tool-logs/${encodeURIComponent(callId)}`)
}

export function backgroundTool(conversationId: string, runId: string, callId: string): Promise<{ task: BackgroundTaskRecord }> {
  return runtimeRequest(`/api/conversations/${conversationId}/runs/${runId}/tools/${encodeURIComponent(callId)}/background`, 'POST')
}

export function fetchBackgroundTasks(conversationId: string): Promise<{ tasks: BackgroundTaskRecord[] }> {
  return runtimeRequest(`/api/conversations/${conversationId}/background-tasks`)
}

export function fetchBackgroundTaskLog(conversationId: string, taskId: string): Promise<ToolLog> {
  return runtimeRequest(`/api/conversations/${conversationId}/background-tasks/${taskId}/log`)
}

export function cancelBackgroundTask(conversationId: string, taskId: string): Promise<{ task: BackgroundTaskRecord }> {
  return runtimeRequest(`/api/conversations/${conversationId}/background-tasks/${taskId}/cancel`, 'POST')
}

// ─── Messages: withdraw / edit ──────────────────
export interface WithdrawResult {
  deletedMessageIds: string[]
  deletedArtifactIds: string[]
}

export async function withdrawMessage(
  messageId: string,
  conversationId: string,
): Promise<WithdrawResult> {
  return json<WithdrawResult>(
    fetch(`/api/messages/${messageId}/withdraw`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversationId }),
    }),
  )
}

export interface EditAndResendResult extends WithdrawResult {
  messages?: MessageRow[] | null
  workflow?: SendMessageResult['workflow'] | null
  newMessage: MessageRow
  runIds: string[]
}

export interface RegenerateResult extends WithdrawResult {
  triggerMessageId: string
  runIds: string[]
}

export async function regenerateLastResponse(conversationId: string): Promise<RegenerateResult> {
  return json<RegenerateResult>(
    fetch(`/api/conversations/${conversationId}/regenerate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversationId }),
    }),
  )
}

export async function editAndResendMessage(
  messageId: string,
  conversationId: string,
  content: string,
): Promise<EditAndResendResult> {
  return json<EditAndResendResult>(
    fetch(`/api/messages/${messageId}/edit`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversationId, content }),
    }),
  )
}

export interface ToggleBookmarkResult {
  bookmarkedMessageIds: string[]
  bookmarked: boolean
}

export async function toggleMessageBookmark(
  messageId: string,
  conversationId: string,
): Promise<ToggleBookmarkResult> {
  return json<ToggleBookmarkResult>(
    fetch(`/api/messages/${messageId}/bookmark`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversationId }),
    }),
  )
}

export interface TogglePinResult {
  pinnedMessageIds: string[]
  pinned: boolean
}

export async function toggleMessagePin(
  messageId: string,
  conversationId: string,
): Promise<TogglePinResult> {
  return json<TogglePinResult>(
    fetch(`/api/messages/${messageId}/pin`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversationId }),
    }),
  )
}

// ─── Filesystem (DirPicker) ────────────────────
export interface ListDirResult {
  path: string
  parent: string | null
  entries: Array<{ name: string; isDirectory: boolean; path?: string }>
}

export type ServerPlatform = 'posix' | 'windows'

export async function getServerPlatform(): Promise<ServerPlatform> {
  const res = await json<{ platform: ServerPlatform }>(fetch('/api/platform'))
  return res.platform
}

export async function listDirectory(targetPath?: string): Promise<ListDirResult> {
  const qs = targetPath ? `?path=${encodeURIComponent(targetPath)}` : ''
  return json<ListDirResult>(fetch(`/api/fs/listdir${qs}`))
}

// ─── Filesystem (conversation-scoped, 文件浏览器面板用) ────────
export interface WorkspaceListResult {
  relPath: string
  absolutePath: string
  parent: string | null
  entries: Array<{ name: string; isDirectory: boolean; size?: number }>
}

export async function workspaceListDir(
  conversationId: string,
  relPath = '',
): Promise<WorkspaceListResult> {
  const qs = relPath ? `?path=${encodeURIComponent(relPath)}` : ''
  return json<WorkspaceListResult>(fetch(`/api/conversations/${conversationId}/fs/listdir${qs}`))
}

export interface WorkspaceReadResult {
  path: string
  absolutePath: string
  cwd: string
  size: number
  content: string
  truncated: boolean
}

export async function workspaceReadFile(
  conversationId: string,
  relPath: string,
): Promise<WorkspaceReadResult> {
  return json<WorkspaceReadResult>(
    fetch(`/api/conversations/${conversationId}/fs/read?path=${encodeURIComponent(relPath)}`),
  )
}

export interface WorkspaceWriteResult {
  path: string
  absolutePath: string
  cwd: string
  bytes: number
}

export async function workspaceWriteFile(
  conversationId: string,
  relPath: string,
  content: string,
): Promise<WorkspaceWriteResult> {
  return json<WorkspaceWriteResult>(
    fetch(`/api/conversations/${conversationId}/fs/write`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: relPath, content }),
    }),
  )
}

// ─── Artifacts ─────────────────────────────────
export async function fetchArtifacts(): Promise<ArtifactListItem[]> {
  const { artifacts } = await json<{ artifacts: ArtifactListItem[] }>(fetch('/api/artifacts'))
  return artifacts
}

export async function fetchArtifact(artifactId: string): Promise<ArtifactRow> {
  const { artifact } = await json<{ artifact: ArtifactRow }>(
    fetch(`/api/artifacts/${artifactId}`),
  )
  return artifact
}

export async function fetchArtifactVersions(artifactId: string): Promise<ArtifactRow[]> {
  const { versions } = await json<{ versions: ArtifactRow[] }>(
    fetch(`/api/artifacts/${artifactId}/versions`),
  )
  return versions
}

/** 以 artifactId 为父，提交编辑后的内容为新版本（version+1）；返回新产物行。 */
export async function createArtifactVersion(
  artifactId: string,
  body: { content: unknown; title?: string },
): Promise<ArtifactRow> {
  const { artifact } = await json<{ artifact: ArtifactRow }>(
    fetch(`/api/artifacts/${artifactId}/versions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  )
  return artifact
}

export async function deleteArtifact(artifactId: string): Promise<void> {
  await json<{ ok: true }>(
    fetch(`/api/artifacts/${artifactId}`, { method: 'DELETE' }),
  )
}

// ─── Attachments ───────────────────────────────
export async function fetchAttachments(conversationId: string): Promise<AttachmentRow[]> {
  const { attachments } = await json<{ attachments: AttachmentRow[] }>(
    fetch(`/api/conversations/${conversationId}/attachments`),
  )
  return attachments
}

export async function uploadAttachment(
  conversationId: string,
  file: File,
): Promise<AttachmentRow> {
  const form = new FormData()
  form.append('file', file)
  const res = await fetch(`/api/conversations/${conversationId}/attachments`, {
    method: 'POST',
    body: form,
  })
  if (!res.ok) {
    const body = await res.text()
    throw new Error(`HTTP ${res.status}: ${body || res.statusText}`)
  }
  const { attachment } = (await res.json()) as { attachment: AttachmentRow }
  return attachment
}

export async function deleteAttachment(attachmentId: string): Promise<void> {
  await json<{ ok: true }>(fetch(`/api/attachments/${attachmentId}`, { method: 'DELETE' }))
}

export function attachmentDownloadUrl(attachmentId: string): string {
  return `/api/attachments/${attachmentId}`
}

// ─── Usage / Analytics ─────────────────────────────
export interface UsageBucket {
  inputTokens: number
  outputTokens: number
  cacheReadTokens: number
  cacheCreationTokens: number
  totalTokens: number
  runs: number
}

export interface UsageSummary {
  today: UsageBucket
  week: UsageBucket
  allTime: UsageBucket
  topConversations: Array<{
    id: string
    title: string
    totalTokens: number
    runs: number
    updatedAt: number
  }>
  byAgent: Array<{
    agentId: string
    name: string
    adapterName?: string | null
    driverKind?: string | null
    totalTokens: number
    runs: number
  }>
  byModel: Array<{ model: string; totalTokens: number; runs: number }>
}

export async function fetchUsageSummary(): Promise<UsageSummary> {
  return json<UsageSummary>(fetch('/api/usage/summary'))
}

export interface ProviderInstanceSummary {
  id: string
  driverKind: string
  displayName: string
  accentColor?: string | null
  enabled: boolean
  config?: {
    acpAgentId?: string | null
    homeMode?: string
  }
  lastSnapshot?: {
    status?: string
    statusMessage?: string | null
    checkedAt?: number | null
    auth?: {
      authenticated?: boolean
      accountLabel?: string | null
    }
  } | null
}

export async function fetchProviderInstances(): Promise<ProviderInstanceSummary[]> {
  const data = await json<{ instances?: ProviderInstanceSummary[] }>(fetch('/api/providers/instances'))
  return Array.isArray(data.instances) ? data.instances : []
}

export async function fetchProviderInstanceUsage(
  instanceId: string,
): Promise<{ limits: unknown }> {
  return json<{ limits: unknown }>(
    fetch(`/api/providers/instances/${encodeURIComponent(instanceId)}/usage`),
  )
}

// ─── Mobile companion connection hints ─────────────
export interface ConnectionHint {
  kind: 'tailscale' | 'lan' | 'local'
  label: string
  host: string
  url: string
  interfaceName?: string
}

export async function fetchConnectionHints(): Promise<ConnectionHint[]> {
  const { hints } = await json<{ hints: ConnectionHint[] }>(fetch('/api/connection-hints'))
  return hints
}

// ─── App Settings (全局 API key) ───────────────
export async function fetchAppSettings(): Promise<AppSettingsRow> {
  const { settings } = await json<{ settings: AppSettingsRow }>(fetch('/api/settings'))
  return settings
}

export interface AppSettingsPatchBody {
  allowCrossConversationWrite?: boolean
  defaultWorkflowId?: string | null
  workflowAgentLimit?: number
  guardrailsConfig?: GuardrailsConfig | null
  anthropicApiKey?: string | null
  anthropicBaseUrl?: string | null
  openaiApiKey?: string | null
  deepseekApiKey?: string | null
  arkApiKey?: string | null
  companionMode?: 'off' | 'lan' | 'tailnet'
  mobileDeviceToken?: string | null
  deploymentPublishEnabled?: boolean
  deploymentPublishDir?: string | null
  deploymentPublicBaseUrl?: string | null
}

export async function updateAppSettings(patch: AppSettingsPatchBody): Promise<AppSettingsRow> {
  const { settings } = await json<{ settings: AppSettingsRow }>(
    fetch('/api/settings', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    }),
  )
  return settings
}

export async function regenerateMobileDeviceToken(): Promise<AppSettingsRow> {
  const { settings } = await json<{ settings: AppSettingsRow }>(
    fetch('/api/settings/mobile-token', { method: 'POST' }),
  )
  return settings
}
