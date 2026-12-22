/**
 * Pure TypeScript entity types shared by the Next.js frontend.
 * Runtime persistence is handled by the Python FastAPI backend (backend/app/db/).
 */

import type {
  AdapterName,
  ApprovalMode,
  ArtifactContent,
  ArtifactType,
  MessagePart,
  ModelProvider,
  GuardrailsConfig,
  RunState,
  RunPhase,
  RunStopReason,
} from '@/shared/types'

export interface AgentRow {
  id: string
  name: string
  avatar: string
  description: string
  capabilities: string[]
  systemPrompt: string
  adapterName: AdapterName
  providerInstanceId?: string | null
  providerOptions?: Record<string, unknown>
  modelProvider: ModelProvider | null
  modelId: string | null
  apiKey: string | null
  apiBaseUrl: string | null
  toolNames: string[]
  isBuiltin: boolean
  isOrchestrator: boolean
  supportsVision: boolean
  createdAt: number
}
export type AgentInsert = AgentRow

export interface RuntimeModelOverride {
  modelId?: string | null
  reasoningEffort?: string | null
}

export interface ConversationRuntimeOverrides {
  agents?: Record<string, RuntimeModelOverride>
  workflowNodes?: Record<string, Record<string, RuntimeModelOverride>>
}

export interface BotProfile {
  avatar: string
  purpose: string
}

export type BotState = 'pending' | 'active' | 'archived' | 'corrupted'
export type BotSourceKind = 'agent' | 'workflow'

export interface BotChatSummary {
  conversationId: string
  title: string
  isPrimary: boolean
  archived: boolean
  workspaceMode: 'sandbox' | 'local'
  workspaceBoundPath: string | null
  createdAt: number
  updatedAt: number
}

export interface BotMemoryGrant {
  botId: string
  scopeKind: 'group_chat' | 'workflow_node'
  scopeId: string
  nodeId: string
  scopeLabel?: string
  createdAt: number
  updatedAt: number
}

export interface BotImpactRef {
  id: string
  name: string
  nodeIds?: string[]
}

export interface BotImpactSummary {
  groups: BotImpactRef[]
  workflows: BotImpactRef[]
}

export interface BotRecord {
  id: string
  name: string
  avatar: string
  purpose: string
  sourceKind: BotSourceKind
  agentId: string | null
  workflowId: string | null
  modelId: string | null
  reasoningEffort: string | null
  memoryEnabled: boolean
  revision: number
  soulHash: string
  memoryHash: string
  state: BotState
  primaryConversationId: string | null
  chats: BotChatSummary[]
  impacts?: BotImpactSummary
  memoryGrants?: BotMemoryGrant[]
  createdAt: number
  updatedAt: number
}

export interface BotMember extends Partial<BotProfile> {
  id: string
  name: string
  agentId: string
  workflowId?: string | null
  modelId?: string
  reasoningEffort?: string
  state?: BotState
  missing?: boolean
  memoryGranted?: boolean
}

export interface BotGroup {
  members: BotMember[]
  defaultBotId: string | null
}

export interface ConversationRow {
  botGroup?: BotGroup | null
  isBot?: boolean
  botId?: string | null
  isPrimaryBotChat?: boolean
  botProfile?: BotProfile | null
  id: string
  title: string
  mode: 'single' | 'group'
  agentIds: string[]
  pinnedMessageIds: string[]
  bookmarkedMessageIds: string[]
  archived: boolean
  pinnedAt: number | null
  fsWriteApprovalMode: 'auto' | 'review'
  approvalMode?: ApprovalMode
  runTokenBudget?: number | null
  workflowId?: string | null
  runtimeOverrides?: ConversationRuntimeOverrides
  createdAt: number
  updatedAt: number
}
export type ConversationInsert = ConversationRow

export interface ConversationWithMeta extends ConversationRow {
  workspaceMode: 'sandbox' | 'local'
  workspaceBoundPath: string | null
}

export interface MessageUsage {
  inputTokens: number
  outputTokens: number
  cacheReadTokens: number
}

export interface MessageRow {
  botId?: string | null
  botName?: string | null
  id: string
  conversationId: string
  role: 'user' | 'agent' | 'system'
  agentId: string | null
  parts: MessagePart[]
  status: 'streaming' | 'complete' | 'error' | 'aborted'
  parentMessageId: string | null
  mentionedAgentIds: string[]
  runId: string | null
  parentRunId?: string | null
  usage: MessageUsage | null
  createdAt: number
}
export type MessageInsert = MessageRow

export interface ArtifactRow {
  id: string
  conversationId: string
  type: ArtifactType
  title: string
  content: ArtifactContent
  version: number
  parentArtifactId: string | null
  createdByAgentId: string
  createdAt: number
}
export type ArtifactInsert = ArtifactRow

export interface WorkspaceRow {
  id: string
  conversationId: string
  rootPath: string
  mode: 'sandbox' | 'local'
  boundPath: string | null
  createdAt: number
}
export type WorkspaceInsert = WorkspaceRow

export interface AttachmentRow {
  id: string
  conversationId: string
  kind: 'image' | 'file'
  fileName: string
  filePath: string
  size: number
  mimeType: string
  createdAt: number
}
export type AttachmentInsert = AttachmentRow

export interface RunUsage {
  inputTokens: number
  outputTokens: number
  cacheCreationTokens: number
  cacheReadTokens: number
  lastInputTokens?: number
  model?: string
}

export interface AgentRunRow {
  id: string
  conversationId: string
  agentId: string
  triggerMessageId: string | null
  status: 'queued' | 'running' | 'complete' | 'failed' | 'aborted' | 'interrupted'
  state?: RunState
  phase?: RunPhase | null
  stopReason?: RunStopReason | null
  restartCount?: number
  wakeAt?: number | null
  resumable?: boolean
  canRollback?: boolean
  pausedAt?: number | null
  error: string | null
  parentRunId: string | null
  hasStructuredOutput?: boolean
  workflowNodeRunId?: string | null
  usage: RunUsage | null
  startedAt: number
  finishedAt: number | null
}
export type AgentRunInsert = AgentRunRow

export interface ContextSummaryRow {
  id: string
  conversationId: string
  summary: string
  coveredUntilMessageId: string
  coveredUntilCreatedAt: number
  sourceMessageCount: number
  tokenEstimate: number
  modelProvider: ModelProvider | null
  modelId: string | null
  createdAt: number
}
export type ContextSummaryInsert = ContextSummaryRow

export interface AppSettingsRow {
  id: string
  anthropicApiKey: string | null
  anthropicBaseUrl: string | null
  openaiApiKey: string | null
  deepseekApiKey: string | null
  arkApiKey: string | null
  companionMode: 'off' | 'lan' | 'tailnet'
  mobileDeviceToken: string | null
  deploymentPublishEnabled: boolean
  deploymentPublishDir: string | null
  deploymentPublicBaseUrl: string | null
  guardrailsConfig?: GuardrailsConfig | null
  allowCrossConversationRead?: boolean
  allowCrossConversationWrite?: boolean
  workflowAgentLimit?: number
  defaultWorkflowId?: string | null
  updatedAt: number
}
export type AppSettingsInsert = AppSettingsRow
