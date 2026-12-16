import { expect, test } from '@playwright/test'

test.describe.configure({ timeout: 120_000 })

test('画布运行工作流并在刷新后恢复节点状态与输出', async ({ page, request }) => {
  const id = `wf-e2e-${Date.now()}`
  const title = '端到端工作流'
  const nodes = [
    { id: 'start', position: { x: 0, y: 0 }, data: { kind: 'start', title: '开始' } },
    { id: 'worker', position: { x: 320, y: 0 }, data: { kind: 'agent', title: 'Mock 节点', agentId: 'ag_e2e_mock', allowTools: false } },
    { id: 'finish', position: { x: 640, y: 0 }, data: { kind: 'output', title: '汇总', outputType: 'message' } },
  ]
  const edges = [{ id: 'first', source: 'start', target: 'worker' }, { id: 'second', source: 'worker', target: 'finish' }]
  const saved = await request.post('/api/workflows', { data: { id, name: title, nodes, edges } })
  expect(saved.status()).toBe(201)

  await page.goto('/')
  await page.getByRole('button', { name: '编排', exact: true }).click()
  const runButton = page.getByRole('button', { name: '运行工作流', exact: true })
  await expect(runButton).toBeEnabled()
  await runButton.click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('textbox', { name: '输入', exact: true }).fill('你好')
  await dialog.getByRole('button', { name: '新建运行' }).click()
  await expect(page.locator('[data-node-status="completed"]')).toHaveCount(3)
  await page.reload()
  const canvas = page.locator('.workflow-canvas-root')
  if (!(await canvas.isVisible())) await page.getByRole('button', { name: '编排', exact: true }).click()
  await expect(page.locator('[data-node-status="completed"]')).toHaveCount(3, { timeout: 30_000 })
  await canvas.getByText('Mock 节点', { exact: true }).click()
  await expect(page.getByRole('region', { name: 'Agent 节点配置' })).toBeVisible()
  await canvas.getByRole('button', { name: '高级设置与日志', exact: true }).click()
  await expect(page.getByLabel('节点实时日志')).toContainText('Mock Agent')
  const snapshot = async () => (await (await request.get(`/api/workflows/${id}/snapshot`)).json())
  const previousRunId = (await snapshot()).activeRun.runId
  await canvas.getByRole('button', { name: '关闭配置面板' }).click()
  const dock = canvas.getByRole('region', { name: 'Agent 节点配置' })
  const newPrompt = '这是刚修改的任务'
  await dock.getByRole('textbox', { name: '任务指令' }).fill(newPrompt)
  await dock.getByRole('button', { name: '单步运行' }).click()
  await expect.poll(async () => {
    const state = await snapshot()
    if (state.activeRun?.runId === previousRunId || state.activeRun?.status !== 'completed') return null
    const attempt = state.nodeRuns.find((item: { node_id: string }) => item.node_id === 'worker')
    return attempt ? JSON.parse(attempt.input_snapshot_json).prompt : null
  }).toBe(newPrompt)

  const originalNode = canvas.locator('.react-flow__node').filter({ hasText: 'Mock 节点' })
  await originalNode.getByRole('button', { name: '复制节点' }).click()
  await expect(canvas.getByText('Mock 节点 副本', { exact: true })).toBeVisible()
  await dock.getByRole('button', { name: '单步运行' }).click()
  await expect.poll(async () => {
    const state = await snapshot()
    const copy = state.workflow.nodes.find((item: { data: { title: string } }) => item.data.title === 'Mock 节点 副本')
    return copy && state.nodeRuns.some((item: { node_id: string; status: string }) =>
      item.node_id === copy.id && item.status === 'completed')
  }).toBe(true)
})


test('从右键菜单落卡，保存 Agent 节点配置并设置全局默认', async ({ page, request }) => {
  const stamp = Date.now()
  const workflowId = `wf-agent-first-${stamp}`
  const providerName = `画布测试 Codex ${stamp}`
  const provider = await request.post('/api/providers/instances', {
    data: { driverKind: 'codex', displayName: providerName },
  })
  expect(provider.status()).toBe(201)
  const { instance } = await provider.json()
  expect((await request.post('/api/workflows', { data: { id: workflowId, name: 'Agent-first 画布', nodes: [], edges: [] } })).status()).toBe(201)
  await page.addInitScript((id) => window.sessionStorage.setItem('agenthub:active-workflow', id), workflowId)
  await page.route(`**/api/providers/instances/${instance.id}/probe`, (route) => route.fulfill({ json: {
    snapshot: { status: 'ready', models: [{ id: 'fixture-model', name: '测试模型', effortLevels: ['low', 'high'] }] },
  } }))

  await page.goto('/')
  await page.getByRole('button', { name: '编排', exact: true }).click()
  const canvas = page.locator('.workflow-canvas-root')
  await expect(canvas.getByText('右键画布选择本机 Agent 开始编排')).toBeVisible()
  await expect(canvas.getByRole('button', { name: '运行工作流', exact: true })).toBeEnabled()
  await canvas.locator('.react-flow__pane').click({ button: 'right', position: { x: 170, y: 130 } })
  const menu = canvas.getByLabel('画布右键菜单')
  await expect(menu.getByRole('button', { name: new RegExp(providerName) })).toBeVisible()
  await expect(menu.getByRole('button', { name: 'E2E Mock' })).toHaveCount(0)
  await expect(menu.getByRole('searchbox')).toHaveCount(0)
  await expect(menu.getByRole('button', { name: '条件分支' })).toHaveCount(0)
  await menu.getByRole('button', { name: '更多节点' }).hover()
  await expect(menu.getByRole('button', { name: '条件分支' })).toBeVisible()
  await menu.getByRole('button', { name: new RegExp(providerName) }).click()

  const dock = canvas.getByRole('region', { name: 'Agent 节点配置' })
  await expect(dock).toBeVisible()
  await expect(canvas.getByRole('complementary')).toHaveCount(0)
  await expect(dock.getByRole('button', { name: '选择推理程度' })).toHaveCount(0)
  const prompt = '审查接口契约，并整理测试覆盖。'
  await dock.getByRole('textbox', { name: '任务指令' }).fill(prompt)
  await dock.getByRole('button', { name: '选择模型' }).click()
  await page.getByRole('button', { name: '探测模型' }).click()
  await page.getByRole('button', { name: '测试模型', exact: true }).click()
  await dock.getByRole('button', { name: '选择推理程度' }).click()
  await page.getByRole('button', { name: 'high', exact: true }).click()
  await dock.getByRole('button', { name: '选择审批模式' }).click()
  await page.getByRole('button', { name: '自动', exact: true }).click()
  await expect.poll(async () => {
    const data = await (await request.get(`/api/workflows/${workflowId}/snapshot`)).json()
    return data.workflow.nodes[0]?.data
  }).toMatchObject({ providerInstanceId: instance.id, prompt, modelId: 'fixture-model',
    providerOptions: { reasoningEffort: 'high' }, approvalMode: 'auto' })

  const cardTitle = canvas.getByText(providerName, { exact: true })
  await dock.getByRole('button', { name: '选择模型' }).click()
  const manualModel = page.getByRole('textbox', { name: '手动输入模型 ID' })
  await expect(manualModel).toHaveValue('fixture-model')
  await manualModel.press('Escape')
  await expect(manualModel).toBeHidden()
  await expect(dock).toBeVisible()

  await canvas.getByRole('button', { name: '高级设置与日志' }).click()
  const inspector = canvas.getByRole('complementary')
  await inspector.getByRole('button', { name: '选择模型' }).click()
  await manualModel.fill('model-from-inspector')
  await page.getByRole('button', { name: '应用', exact: true }).click()
  await inspector.getByRole('button', { name: '关闭配置面板' }).click()
  await dock.getByRole('button', { name: '选择模型' }).click()
  await expect(manualModel).toHaveValue('model-from-inspector')
  await manualModel.press('Escape')

  await cardTitle.dblclick()
  const titleEdit = canvas.locator('.react-flow__node').getByRole('textbox')
  await titleEdit.fill('不会保存的标题')
  await titleEdit.press('Escape')
  await expect(cardTitle).toBeVisible()
  await expect(dock).toBeVisible()

  const viewport = canvas.locator('.react-flow__viewport')
  const transform = await viewport.evaluate((element) => element.style.transform)
  await dock.getByRole('textbox', { name: '任务指令' }).evaluate(async (element) => {
    element.style.height = '260px'
    await new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())))
  })
  expect(await viewport.evaluate((element) => element.style.transform)).toBe(transform)
  const bounds = await cardTitle.boundingBox()
  if (!bounds) throw new Error('Agent 节点不可见')
  await page.mouse.move(bounds.x + 12, bounds.y + 8)
  await page.mouse.down()
  await page.mouse.move(bounds.x + 80, bounds.y + 20, { steps: 6 })
  await expect(dock).toHaveCount(0)
  await page.mouse.up()
  await expect(dock).toBeVisible()

  await page.keyboard.press('Escape')
  await expect(dock).toHaveCount(0)
  const star = canvas.getByRole('button', { name: '全局默认工作流' })
  await star.click()
  await expect(star).toHaveAttribute('aria-pressed', 'true')
  await expect.poll(async () => (await (await request.get('/api/settings')).json()).settings.defaultWorkflowId).toBe(workflowId)
  await star.click()
  await expect(star).toHaveAttribute('aria-pressed', 'false')
})
