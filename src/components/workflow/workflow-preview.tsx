'use client'

import { Fragment } from 'react'
import { ArrowRight, Bot, Workflow } from 'lucide-react'

import { AgentAvatar } from '@/components/agent-avatar'
import type { AgentRow } from '@/db/schema'
import type { WorkflowDocument } from '@/lib/workflow-model'
import { workflowPreviewStages } from '@/lib/workflow-preview'
import type { WorkflowExternalAgent } from '@/lib/ws/workflow-ws-service'

import { ProviderLogo, supportsProviderLogo } from './provider-logo'

export function WorkflowPreview({ workflow, workflows, agents, catalog }: {
  workflow: WorkflowDocument
  workflows: WorkflowDocument[]
  agents: AgentRow[]
  catalog: WorkflowExternalAgent[]
}) {
  const stages = workflowPreviewStages(workflow)
  if (!stages.length) return <p className="text-xs text-muted-foreground">此工作流尚未添加 Agent 或 Bot 节点。</p>
  return <div aria-label="工作流链路" className="flex max-h-32 flex-wrap items-center gap-1.5 overflow-auto py-0.5">
    {stages.map((stage, index) => <Fragment key={stage[0].id}>
      {index > 0 && <ArrowRight aria-hidden className="size-3 shrink-0 text-muted-foreground" />}
      <ul className="flex min-w-0 flex-wrap gap-1.5">
        {stage.map(({ id, data }) => {
          const agent = agents.find((item) => item.id === data.agentId)
          const providerId = agent?.providerInstanceId ?? data.providerInstanceId
          const entry = catalog.find((item) => data.agentId && item.agentId === data.agentId)
            ?? catalog.find((item) => providerId && item.providerInstanceId === providerId)
          const driverKind = entry?.driverKind ?? agent?.adapterName
          const models = entry?.snapshot?.models ?? []
          const modelId = data.modelId ?? agent?.modelId
          const model = modelId ? models.find((item) => item.id === modelId) : models.find((item) => item.isDefault)
          const inheritedEffort = agent?.providerOptions?.reasoningEffort
          const effort = data.providerOptions?.reasoningEffort || (typeof inheritedEffort === 'string' ? inheritedEffort : '')
            || model?.defaultReasoningEffort
          const isChild = data.kind === 'sub_workflow'
          const name = isChild ? workflows.find((item) => item.id === data.subWorkflowId)?.name ?? data.title
            : agent?.name ?? entry?.name ?? data.title
          return <li key={id} title={data.title}
            className="inline-flex min-w-0 items-center gap-1.5 rounded-full border bg-muted/40 px-2 py-1 text-xs">
            {data.kind === 'bot' ? <Bot className="size-3.5" /> : isChild ? <Workflow aria-hidden className="size-3.5 text-muted-foreground" />
              : supportsProviderLogo(driverKind) ? <ProviderLogo driverKind={driverKind}
                acpAgentId={entry?.acpAgentId} accentColor={entry?.accentColor} size={14} forceDark={false} />
              : agent ? <AgentAvatar agent={agent} size="sm" />
              : <Workflow aria-hidden className="size-3.5 text-muted-foreground" />}
            <span className="max-w-44 truncate">{name}</span>
            {!isChild && effort && <span className="text-muted-foreground">{effort}</span>}
          </li>
        })}
      </ul>
    </Fragment>)}
  </div>
}
