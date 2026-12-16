import { Children, isValidElement, type ReactElement, type ReactNode } from 'react'
import { beforeEach, expect, it, vi } from 'vitest'

import { NewConversationDialog } from '@/components/new-conversation-dialog'
import { DialogDescription, DialogTrigger } from '@/components/ui/dialog'
import type { ConversationWithMeta } from '@/db/schema'
import type { WorkflowDocument } from '@/lib/workflow-model'

import { ConversationWorkflow } from './conversation-workflow'

const harness = vi.hoisted(() => ({
  cursor: 0,
  state: new Map<number, unknown>(),
  effects: [] as (() => unknown)[],
  listWorkflows: vi.fn<() => Promise<WorkflowDocument[]>>(),
  cachedWorkflow: undefined as WorkflowDocument | undefined,
}))

vi.mock('react', async (importOriginal) => ({
  ...await importOriginal<typeof import('react')>(),
  useState<T>(initial?: T) {
    const index = harness.cursor++
    if (!harness.state.has(index)) harness.state.set(index, initial)
    return [harness.state.get(index), (value: T | ((previous: T) => T)) => {
      const previous = harness.state.get(index) as T
      harness.state.set(index, typeof value === 'function' ? (value as (previous: T) => T)(previous) : value)
    }]
  },
  useEffect(effect: () => unknown) { harness.effects.push(effect) },
}))

vi.mock('@/stores/app-store', () => ({
  useAgentList: () => [],
  useAppStore: (select: (state: { conversations: object; workflowRuns: object }) => unknown) =>
    select({ conversations: {}, workflowRuns: {} }),
}))

vi.mock('@/stores/workflow-store', () => ({
  useWorkflowStore: (select: (state: { workflows: Record<string, WorkflowDocument | undefined> }) => unknown) =>
    select({ workflows: { default: harness.cachedWorkflow } }),
}))

vi.mock('@/lib/api', () => ({ getServerPlatform: async () => 'posix' }))
vi.mock('@/lib/ws/workflow-ws-service', () => ({
  listWorkflows: harness.listWorkflows,
  fetchWorkflowProviders: async () => ({ externalCatalog: [] }),
}))

const workflow: WorkflowDocument = {
  id: 'default', name: '服务端编排', description: '', nodes: [], edges: [], updatedAt: 0, isDefault: true,
}

type ViewProps = {
  children?: ReactNode
  render?: ReactElement<{ 'aria-label': string }>
  checked?: boolean
  placeholder?: string
  value?: string
  onChange?: (event: { target: { value: string } }) => void
  onClick?: () => void
  onOpenChange?: (open: boolean) => void
}

function renderView(render: () => ReactElement) {
  harness.cursor = 0
  harness.effects = []
  return render() as ReactElement<ViewProps>
}

function elements(node: ReactNode): ReactElement<ViewProps>[] {
  return Children.toArray(node).flatMap((child) =>
    isValidElement<ViewProps>(child) ? [child, ...elements(child.props.children)] : [])
}

async function loadEffects() {
  harness.effects.forEach((effect) => effect())
  await harness.listWorkflows.mock.results.at(-1)?.value
}

beforeEach(() => {
  harness.state.clear()
  harness.cachedWorkflow = undefined
  harness.listWorkflows.mockReset().mockResolvedValue([workflow])
})

it('preselects the default, allows opting out, and resets the form on cancel', async () => {
  const onOpenChange = vi.fn()
  const render = (open = true) => renderView(() => NewConversationDialog({ open, onOpenChange }))
  const getSelect = (view: ReactElement<ViewProps>) => elements(view).find((element) => element.type === 'select')!

  render()
  await loadEffects()
  let view = render()
  expect(getSelect(view).props.value).toBe(workflow.id)
  expect(elements(view).some((element) => element.props.children === '参与 Agent 由编排自动关联')).toBe(true)

  getSelect(view).props.onChange!({ target: { value: '' } })
  view = render()
  expect(getSelect(view).props.value).toBe('')
  expect(elements(view).some((element) => Children.toArray(element.props.children).includes('暂无可用 Agent'))).toBe(true)
  elements(view).find((element) => element.props.placeholder === '留空自动命名')!
    .props.onChange!({ target: { value: '旧标题' } })
  elements(view).filter((element) => element.type === 'input')[1].props.onChange!({ target: { value: '' } })
  view = render()
  const path = elements(view).find((element) => element.props.placeholder === '/Users/me/projects/foo')!
  path.props.onChange!({ target: { value: '/old/path' } })
  view = render()
  elements(view).find((element) => element.props.children === '取消')!.props.onClick!()
  expect(onOpenChange).toHaveBeenCalledWith(false)

  render(false)
  render()
  await loadEffects()
  view = render()
  expect(getSelect(view).props.value).toBe(workflow.id)
  expect(elements(view).find((element) => element.props.placeholder === '留空自动命名')?.props.value).toBe('')
  expect(elements(view).some((element) => element.props.placeholder === '/Users/me/projects/foo')).toBe(false)
})

it('shows the current bound workflow name and global reuse hint over stale cache data', async () => {
  harness.cachedWorkflow = { ...workflow, name: '旧缓存编排', isDefault: false }
  const conversation = { id: 'conversation', workflowId: workflow.id } as ConversationWithMeta
  const render = () => renderView(() => ConversationWorkflow({ conversation }))
  const firstView = render()
  expect(elements(firstView).find((element) => element.type === DialogTrigger)?.props.render?.props['aria-label'])
    .toBe('运行工作流 · 旧缓存编排')

  firstView.props.onOpenChange!(true)
  render()
  await loadEffects()
  const view = elements(render())
  expect(view.find((element) => element.type === DialogTrigger)?.props.render?.props['aria-label'])
    .toBe('运行工作流 · 服务端编排')
  expect(view.find((element) => element.type === DialogDescription)?.props.children).toContain('全局默认编排')
})
