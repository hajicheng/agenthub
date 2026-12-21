import { describe, expect, it } from 'vitest'

import type { WorkflowDocument, WorkflowNode, WorkflowNodeKind } from './workflow-model'
import { workflowPreviewStages } from './workflow-preview'

function node(id: string, kind: WorkflowNodeKind = 'agent'): WorkflowNode {
  return { id, type: 'workflowNode', position: { x: 0, y: 0 }, data: { kind, title: id, description: '' } }
}

function preview(nodes: WorkflowNode[], links: [string, string, string?][]) {
  const doc: WorkflowDocument = {
    id: 'test', name: 'test', description: '', updatedAt: 0, nodes,
    edges: links.map(([source, target, sourceHandle], index) => ({ source, target, sourceHandle, id: String(index) })),
  }
  return workflowPreviewStages(doc).map((stage) => stage.map((item) => item.id))
}

describe('workflow preview', () => {
  it('keeps each Bot or group as a single stage before downstream agents', () => {
    expect(preview([node('team', 'bot'), node('finish')], [['team', 'finish']])).toEqual([['team'], ['finish']])
  })

  it('follows graph dependencies and groups parallel Agent nodes', () => {
    expect(preview([node('join'), node('left'), node('entry'), node('right'), node('condition', 'condition')], [
      ['entry', 'condition'], ['condition', 'left', 'true'], ['condition', 'right', 'false'],
      ['left', 'join'], ['right', 'join'],
    ])).toEqual([['entry'], ['left', 'right'], ['join']])
  })

  it('ignores loop back edges and includes a subworkflow as an executable step', () => {
    expect(preview([node('start', 'start'), node('body'), node('repeat', 'loop'), node('child', 'sub_workflow')], [
      ['start', 'body'], ['body', 'repeat'], ['repeat', 'body', 'repeat'], ['repeat', 'child', 'exit'],
    ])).toEqual([['body'], ['child']])
  })

  it('gives an empty preview for a blank definition and keeps cyclic drafts finite', () => {
    expect(preview([], [])).toEqual([])
    expect(preview([node('a'), node('b')], [['a', 'b'], ['b', 'a']])).toEqual([['a', 'b']])
  })
})
