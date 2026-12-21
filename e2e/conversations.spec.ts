import { expect, test, type Page } from '@playwright/test'

const MOCK_AGENT = 'E2E Mock'
const CONV_TITLE = `与 ${MOCK_AGENT} 的对话`

async function createChat(page: Page) {
  await page.getByRole('button', { name: '新建对话' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await dialog.getByLabel('工作流编排').selectOption('')
  await dialog.getByRole('button').filter({ hasText: MOCK_AGENT }).first().click()
  await dialog.getByRole('button', { name: '创建' }).click()
  await expect(dialog).toBeHidden()
}

test('输入框切换工作目录并保留历史与最近目录', async ({ page }) => {
  await page.goto('/')
  await createChat(page)
  const control = page.getByRole('button', { name: /^工作目录：/ })
  await expect(control).toHaveText('无项目')
  await control.click()
  await page.getByText('打开本地目录…', { exact: true }).click()
  const input = page.getByLabel('本地目录路径')
  await expect(input).toBeEnabled()
  await input.fill(process.cwd())
  await page.getByRole('button', { name: '选择此目录' }).click()
  await expect(control).toHaveAttribute('aria-label', `工作目录：${process.cwd()}`)
  const composer = page.getByTestId('composer-input')
  await composer.fill('workspace-switch-test')
  await composer.press('Enter')
  const message = page.locator('main').getByText('workspace-switch-test', { exact: true }).first()
  await expect(message).toBeVisible()
  await expect(control).toBeEnabled()
  await control.click()
  await page.getByText('无项目（沙箱）', { exact: true }).click()
  await page.getByRole('dialog').getByText('取消', { exact: true }).click()
  await expect(control).toHaveAttribute('aria-label', `工作目录：${process.cwd()}`)
  await control.click()
  await page.getByText('无项目（沙箱）', { exact: true }).click()
  await page.getByRole('button', { name: '确认切换' }).click()
  await expect(control).toHaveText('无项目')
  await expect(message).toBeVisible()
  await control.click()
  await expect(page.getByRole('menu').getByText(process.cwd(), { exact: true })).toBeVisible()
})

test('全局消息搜索显示匹配结果', async ({ page }) => {
  await page.goto('/')
  await createChat(page)

  const keyword = `searchable${Date.now()}`
  const composer = page.getByTestId('composer-input')
  await composer.fill(keyword)
  await composer.press('Enter')
  await expect(page.locator('main').getByText(keyword, { exact: true }).first()).toBeVisible()
  await page.getByRole('button', { name: '搜索消息内容' }).click()
  const search = page.getByPlaceholder('搜索所有会话的消息…')
  await search.fill(keyword)
  await expect(page.getByRole('option').filter({ hasText: keyword }).first()).toBeVisible()

  await search.fill(`missing${Date.now()}`)
  await expect(page.getByText('没有找到匹配的消息')).toBeVisible()
})

test('群聊由主 Agent 接收普通文本', async ({ page, request }) => {
  const workers = ['ag_e2e_mock', 'ag_pm']
  const missingLead = await request.post('/api/conversations', { data: { mode: 'group', agentIds: workers } })
  expect(missingLead.status()).toBe(400)
  const title = `主 Agent 群聊 ${Date.now()}`
  const created = await request.post('/api/conversations', {
    data: { title, mode: 'group', agentIds: ['ag_orchestrator', ...workers] },
  })
  expect(created.status()).toBe(201)

  await page.goto('/')
  await page.locator('aside').getByText(title, { exact: true }).click()

  const composer = page.getByTestId('composer-input')
  await expect(composer).toHaveAttribute('placeholder', /向主 Agent/)
  await composer.fill('@E2E')
  await expect(composer).toHaveValue('@E2E')
  await expect(page.getByText('选择 Agent · ↑↓ 切换 · Enter 确认 · Esc 取消')).toHaveCount(0)
})

test('会话归档 → 取消归档', async ({ page }) => {
  await page.goto('/')
  await createChat(page)

  const sidebar = page.locator('aside')
  await expect(sidebar.getByText(CONV_TITLE).first()).toBeVisible()

  // hover 会话行 → 归档
  await sidebar.getByText(CONV_TITLE).first().hover()
  await page.getByTitle('归档').first().click()

  // 已归档区出现
  await expect(page.getByText(/已归档/)).toBeVisible()

  // 展开已归档 → hover 归档行 → 取消归档
  await page.getByText(/已归档/).click()
  const archivedRow = sidebar.getByText(CONV_TITLE).first()
  await archivedRow.hover()
  await page.getByTitle('取消归档').first().click()

  // 回到主列表（无「已归档」分组时它消失）
  await expect(sidebar.getByText(CONV_TITLE).first()).toBeVisible()
})

test('新建对话复用全局编排，支持快捷运行、任务命令、复制与退出', async ({ page, request }) => {
  test.setTimeout(120_000)
  const stamp = Date.now()
  const workflowId = `wf-conversation-${stamp}`
  const otherId = `${workflowId}-other`
  const workflowName = `全局编排 ${stamp}`
  const conversationTitle = `复用编排 ${stamp}`
  const plainTitle = `普通对话 ${stamp}`
  for (const [id, name] of [[workflowId, workflowName], [otherId, `其他编排 ${stamp}`]]) {
    expect((await request.post('/api/workflows', { data: {
      id, name, nodes: [{ id: 'worker', position: { x: 0, y: 0 }, data: {
        kind: 'agent', title: MOCK_AGENT, agentId: 'ag_e2e_mock', allowTools: false,
      } }], edges: [],
    } })).status()).toBe(201)
  }
  expect((await request.put(`/api/workflows/${workflowId}/default`)).ok()).toBe(true)

  try {
    await page.goto('/')
    const dialog = page.getByRole('dialog')
    const workflowChoice = dialog.getByLabel('工作流编排')
    await page.getByRole('button', { name: '新建对话' }).click()
    await expect(workflowChoice).toHaveValue(workflowId)
    await expect(dialog.getByLabel('工作流链路')).toContainText(MOCK_AGENT)
    await workflowChoice.selectOption(otherId)
    await expect(workflowChoice).toHaveValue(otherId)
    await workflowChoice.selectOption(workflowId)
    await dialog.getByRole('button', { name: '在画布中编辑' }).click()
    const canvas = page.locator('.workflow-canvas-root')
    await expect(canvas.getByRole('button', { name: workflowName, exact: true })).toBeVisible()

    await page.getByRole('button', { name: '对话', exact: true }).click()
    await page.getByRole('button', { name: '新建对话' }).click()
    await expect(workflowChoice).toHaveValue(workflowId)
    await dialog.getByLabel('对话标题').fill(conversationTitle)
    await dialog.getByRole('button', { name: '创建', exact: true }).click()
    await expect(dialog).toBeHidden()

    async function conversation(title: string) {
      const { conversations } = await (await request.get('/api/conversations')).json()
      return conversations.find((item: { title: string }) => item.title === title)
    }
    const linked = await conversation(conversationTitle)
    expect(linked).toMatchObject({ workflowId, mode: 'single', agentIds: ['ag_e2e_mock'] })

    const workflowButton = page.getByRole('button', { name: `运行工作流 · ${workflowName}` })
    await expect(workflowButton).toBeVisible()
    await workflowButton.click()
    await expect(dialog.getByText(/全局默认编排/)).toBeVisible()
    await dialog.getByLabel('输入', { exact: true }).fill('快捷运行任务')
    await dialog.getByRole('button', { name: '开始运行' }).click()
    await expect(dialog.getByRole('status')).toContainText('已启动工作流')
    await page.keyboard.press('Escape')

    async function snapshot() {
      return (await request.get(`/api/workflows/${workflowId}/snapshot`)).json()
    }
    await expect.poll(async () => (await snapshot()).activeRun?.status).toBe('completed')
    const previousRun = (await snapshot()).activeRun.runId

    const task = '检查登录流程并汇报结果'
    const composer = page.getByTestId('composer-input')
    await composer.fill(`/workflow ${task}`)
    await composer.press('Enter')
    await expect(composer).toHaveValue('')
    await expect(page.getByText(`已启动工作流「${workflowName}」`, { exact: false })).toBeVisible()
    await expect.poll(async () => {
      const state = await snapshot()
      if (state.activeRun?.runId === previousRun || state.activeRun?.status !== 'completed') return undefined
      return JSON.parse(state.nodeRuns[0].input_snapshot_json).input.text
    }).toBe(task)

    await workflowButton.click()
    await dialog.getByRole('button', { name: '复制为本会话副本' }).click()
    await expect(canvas.getByRole('button', { name: `${workflowName} 副本`, exact: true })).toBeVisible()
    const rebound = await conversation(conversationTitle)
    expect(rebound.workflowId).toBeTruthy()
    expect(rebound.workflowId).not.toBe(workflowId)
    expect((await (await request.get('/api/settings')).json()).settings.defaultWorkflowId).toBe(workflowId)

    await page.getByRole('button', { name: '对话', exact: true }).click()
    await page.getByRole('button', { name: '新建对话' }).click()
    await expect(workflowChoice).toHaveValue(workflowId)
    await workflowChoice.selectOption('')
    await expect(dialog.getByLabel('工作流链路')).toHaveCount(0)
    await dialog.getByLabel('对话标题').fill(plainTitle)
    await dialog.getByRole('button').filter({ hasText: MOCK_AGENT }).click()
    await dialog.getByRole('button', { name: '创建', exact: true }).click()
    await expect(dialog).toBeHidden()
    expect(await conversation(plainTitle)).toMatchObject({ workflowId: null, mode: 'single', agentIds: ['ag_e2e_mock'] })
  } finally {
    await request.delete('/api/workflows/default')
  }
})
