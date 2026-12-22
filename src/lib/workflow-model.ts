import type { Edge, Node } from '@xyflow/react'
import { z } from 'zod'

export type WorkflowNodeKind =
  | 'start'
  | 'agent'
  | 'condition'
  | 'output'
  | 'human_gate'
  | 'script'
  | 'loop'
  | 'sub_workflow'
  | 'bot'

export type CanvasTool = 'move' | 'hand'

export interface GateOption {
  label: string
  description?: string
}

export const workflowApprovalModeSchema = z.enum(['ask', 'auto', 'full'])
export const workflowProviderOptionsSchema = z.strictObject({
  reasoningEffort: z.string().max(64).nullish(),
  interactionMode: z.string().max(64).nullish(),
  acpConfig: z.record(z.string().max(128), z.string().max(128))
    .refine((values) => Object.keys(values).length <= 16, '最多允许 16 项 ACP 配置').optional(),
})

export interface WorkflowNodeData extends Record<string, unknown> {
  kind: WorkflowNodeKind
  title: string
  description: string
  triggerType?: 'manual' | 'message' | 'schedule' | 'webhook'
  cronExpression?: string | null
  inputPrompt?: string
  botId?: string | null
  targetKind?: 'bot' | 'group' | null
  agentId?: string | null
  providerInstanceId?: string | null
  modelId?: string | null
  providerOptions?: z.infer<typeof workflowProviderOptionsSchema> | null
  approvalMode?: z.infer<typeof workflowApprovalModeSchema> | null
  prompt?: string
  allowTools?: boolean
  threadMode?: 'isolated' | 'reuse'
  reuseFromNodeId?: string | null
  timeoutSeconds?: number
  expression?: string
  outputType?: 'message' | 'artifact'
  outputFormat?: 'markdown' | 'code' | 'html' | 'ppt'
  workspaceStrategy?: 'shared' | 'worktree'
  outputSchema?: Record<string, unknown> | null
  schemaRetries?: number
  fallbackAgentId?: string | null
  gateMode?: 'approve' | 'choice'
  gatePrompt?: string
  gateOptions?: GateOption[]
  gateMultiSelect?: boolean
  command?: string
  failOnNonZero?: boolean
  maxIterations?: number
  subWorkflowId?: string | null
  subWorkflowInput?: string
}

export type WorkflowNode = Node<WorkflowNodeData, 'workflowNode'>

export interface WorkflowEdgeData extends Record<string, unknown> {
  label?: string
}

export type WorkflowEdge = Edge<WorkflowEdgeData>

export interface WorkflowDocument {
  id: string
  name: string
  description: string
  nodes: WorkflowNode[]
  edges: WorkflowEdge[]
  updatedAt: number
  revision?: number
  isDefault?: boolean
  webhookToken?: string | null
  lastScheduledAt?: number | null
}

const gateOptionSchema = z.object({
  label: z.string().min(1),
  description: z.string().default(''),
})

const workflowNodeDataSchema = z.object({
  kind: z.enum(['start', 'agent', 'condition', 'output', 'human_gate', 'script', 'loop', 'sub_workflow', 'bot']),
  title: z.string().min(1),
  description: z.string().default(''),
  triggerType: z.enum(['manual', 'message', 'schedule', 'webhook']).optional(),
  cronExpression: z.string().nullable().optional(),
  inputPrompt: z.string().optional(),
  botId: z.string().nullable().optional(),
  targetKind: z.enum(['bot', 'group']).nullable().optional(),
  agentId: z.string().nullable().optional(),
  providerInstanceId: z.string().max(128).nullish(),
  modelId: z.string().max(200).nullish(),
  providerOptions: workflowProviderOptionsSchema.nullish(),
  approvalMode: workflowApprovalModeSchema.nullish(),
  prompt: z.string().optional(),
  allowTools: z.boolean().optional(),
  threadMode: z.enum(['isolated', 'reuse']).optional(),
  reuseFromNodeId: z.string().nullable().optional(),
  timeoutSeconds: z.number().int().min(1).max(86400).optional(),
  expression: z.string().optional(),
  outputType: z.enum(['message', 'artifact']).optional(),
  outputFormat: z.enum(['markdown', 'code', 'html', 'ppt']).optional(),
  workspaceStrategy: z.enum(['shared', 'worktree']).optional(),
  outputSchema: z.record(z.string(), z.unknown()).nullish().transform((schema) => schema ?? undefined),
  schemaRetries: z.number().int().min(0).max(2).optional(),
  fallbackAgentId: z.string().nullable().optional(),
  gateMode: z.enum(['approve', 'choice']).optional(),
  gatePrompt: z.string().optional(),
  gateOptions: z.array(gateOptionSchema).optional(),
  gateMultiSelect: z.boolean().optional(),
  command: z.string().optional(),
  failOnNonZero: z.boolean().optional(),
  maxIterations: z.number().int().min(1).max(20).optional(),
  subWorkflowId: z.string().nullable().optional(),
  subWorkflowInput: z.string().optional(),
})

export const workflowNodeSchema = z.object({
  id: z.string().min(1),
  type: z.literal('workflowNode').default('workflowNode'),
  position: z.object({ x: z.number(), y: z.number() }),
  data: workflowNodeDataSchema,
})

export const workflowEdgeSchema = z.object({
  id: z.string().min(1),
  source: z.string().min(1),
  target: z.string().min(1),
  sourceHandle: z.string().nullable().optional(),
  targetHandle: z.string().nullable().optional(),
  type: z.string().optional(),
  data: z.object({ label: z.string().optional() }).nullish().transform((data) => data ?? undefined),
})

export const workflowDocumentSchema = z.object({
  id: z.string().min(1),
  name: z.string().min(1),
  description: z.string().default(''),
  nodes: z.array(workflowNodeSchema),
  edges: z.array(workflowEdgeSchema),
  updatedAt: z.number(),
  revision: z.number().int().optional(),
  isDefault: z.boolean().optional(),
  webhookToken: z.string().nullable().optional(),
  lastScheduledAt: z.number().nullable().optional(),
})

export const persistedStoreSchema = z.object({
  activeWorkflowId: z.string().min(1),
  workflows: z.record(z.string(), workflowDocumentSchema),
})

