import type { WorkflowDocument, WorkflowNode } from '@/lib/workflow-model'

export function workflowPreviewStages(workflow: WorkflowDocument): WorkflowNode[][] {
  const nodes = new Map(workflow.nodes.map((node) => [node.id, node]))
  const incoming = new Map(workflow.nodes.map((node) => [node.id, 0]))
  const outgoing = new Map(workflow.nodes.map((node) => [node.id, [] as string[]]))
  for (const edge of workflow.edges) {
    const source = nodes.get(edge.source)
    if (!source || !nodes.has(edge.target) || (source.data.kind === 'loop' && edge.sourceHandle === 'repeat')) continue
    incoming.set(edge.target, (incoming.get(edge.target) ?? 0) + 1)
    outgoing.get(source.id)?.push(edge.target)
  }

  const ready = workflow.nodes.filter((node) => incoming.get(node.id) === 0)
  const depth = new Map<string, number>()
  const visited = new Set<string>()
  const stages: WorkflowNode[][] = []
  const isPreviewNode = (node: WorkflowNode) => node.data.kind === 'agent' || node.data.kind === 'bot' || node.data.kind === 'sub_workflow'
  for (const node of ready) {
    visited.add(node.id)
    const step = depth.get(node.id) ?? 0
    const visible = isPreviewNode(node)
    if (visible) (stages[step] ??= []).push(node)
    for (const targetId of outgoing.get(node.id) ?? []) {
      depth.set(targetId, Math.max(depth.get(targetId) ?? 0, step + Number(visible)))
      const remaining = (incoming.get(targetId) ?? 0) - 1
      incoming.set(targetId, remaining)
      const target = nodes.get(targetId)
      if (!remaining && target) ready.push(target)
    }
  }

  const remaining = workflow.nodes.filter((node) => isPreviewNode(node) && !visited.has(node.id))
  if (remaining.length) stages.push(remaining)
  return stages.filter(Boolean)
}
