import { expect, test } from '@playwright/test'

test('Bot 默认智能体与当前私聊独立切换', async ({ page, request }) => {
  const created = await request.post('/api/bots', { data: { name: '切换助手', agentId: 'ag_frontend' } })
  expect(created.ok()).toBeTruthy()
  const { botId } = await created.json()
  await page.goto('/')
  await page.getByRole('button', { name: 'Bots', exact: true }).click()
  await page.getByRole('region', { name: 'Bots' }).getByText('切换助手', { exact: true }).first().click()
  await page.getByRole('button', { name: 'Bot 设置' }).click()
  await page.getByRole('tab', { name: '执行配置' }).click()
  await page.getByRole('button', { name: '选择智能体与模型' }).click()
  await page.getByLabel('搜索智能体和模型').fill('Reviewer')
  await page.getByRole('button').filter({ hasText: 'Reviewer' }).last().click()
  await page.getByRole('button', { name: '完成', exact: true }).click()
  await page.getByRole('button', { name: '保存执行配置' }).click()
  await expect(page.getByText('默认执行配置已保存')).toBeVisible()
  await page.keyboard.press('Escape')
  const picker = page.getByRole('button', { name: /^模型：/ })
  await expect(picker).toContainText('前端工程师')
  await picker.click()
  await page.getByLabel('当前对话智能体').selectOption('ag_e2e_mock')
  await expect(picker).toContainText('E2E Mock')
  await page.keyboard.press('Escape')
  const input = page.getByTestId('composer-input')
  await input.fill('你好')
  await input.press('Enter')
  await expect(page.locator('[data-role="agent"][data-status="complete"]')).toContainText('你好！我是 Mock Agent')
  const next = await request.post(`/api/bots/${botId}/chats`, { data: {} })
  expect((await next.json()).conversation.agentIds).toEqual(['ag_reviewer'])
})

test('单 Agent Bot 在独立分组中持久化并支持聊天', async ({ page }) => {
  await page.goto('/')
  await page.getByRole('button', { name: 'Bots', exact: true }).click()
  const bots = page.getByRole('region', { name: 'Bots' })
  await bots.getByRole('button', { name: '新建 Bot' }).click()
  const dialog = page.getByRole('dialog', { name: '新建 Bot' })
  await expect(dialog.getByText('E2E Mock')).toHaveCount(0)
  await expect(dialog.getByRole('button', { name: '创建 Bot', exact: true })).toBeDisabled()
  await dialog.getByRole('button', { name: '更换头像' }).click()
  await page.getByRole('button', { name: '狐狸', exact: true }).click()
  await dialog.getByLabel('Bot 名称').fill('测试助手')
  await dialog.getByLabel('职责').fill('检查无障碍设计')
  await dialog.getByRole('button', { name: '选择智能体与模型' }).click()
  await page.getByLabel('搜索智能体和模型').fill('E2E Mock')
  await page.getByRole('button').filter({ hasText: 'E2E Mock' }).last().click()
  await page.getByRole('button', { name: '完成', exact: true }).click()
  await dialog.getByRole('button', { name: /权限 ·/ }).click()
  await page.getByRole('button', { name: /自动评审/ }).click()
  await expect(dialog.getByText('权限 · 自动评审')).toBeVisible()
  await dialog.screenshot({ path: 'test-results/bot-profile.png', animations: 'disabled' })
  await dialog.getByRole('button', { name: '创建 Bot', exact: true }).click()
  await expect(bots.getByText('测试助手', { exact: true })).toBeVisible()
  await expect(page.locator('main').getByText('检查无障碍设计')).toBeVisible()
  const input = page.getByTestId('composer-input')
  await input.fill('你好')
  await input.press('Enter')
  const viewport = page.locator('[data-chat-body] .topbar-scroll-fade [data-slot="scroll-area-viewport"]')
  const checkTurn = async () => {
    // A full-viewport mask can hide both messages in Electron even when the DOM is visible.
    await expect(viewport).toHaveCSS('mask-image', 'none')
    await expect(viewport.locator('[data-role="agent"][data-status="complete"]')).toContainText('你好！我是 Mock Agent')
    await expect(viewport.locator('[data-role="user"]')).toHaveCount(1)
    await expect(viewport.locator('[data-role="user"]')).toContainText('你好')
    await expect(viewport.locator('[data-role="user"]')).toBeInViewport()
    await expect(viewport.locator('[data-role="agent"]')).toBeInViewport()
  }
  await checkTurn()
  await page.reload()
  await page.getByRole('button', { name: 'Bots', exact: true }).click()
  await expect(bots.getByRole('img', { name: '狐狸' })).toBeVisible()
  await expect(bots.getByText('检查无障碍设计')).toBeVisible()
  await bots.getByText('测试助手', { exact: true }).click()
  await checkTurn()
  await bots.getByTitle('归档').click()
  await expect(bots.getByText('测试助手', { exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: /已归档/ }).click()
  await page.getByTitle('取消归档').click()
  await expect(bots.getByText('测试助手', { exact: true })).toBeVisible()
})

test('画布移除发布入口，从侧栏使用已保存的编排创建独立 Bot', async ({ page, request }) => {
  const created = await request.post('/api/workflows', { data: {
    id: 'wf-bot-test', name: '测试编排', edges: [],
    nodes: [{ id: 'first', position: { x: 0, y: 0 }, data: {
      kind: 'agent', title: '执行', agentId: 'ag_e2e_mock',
    } }],
  } })
  expect(created.ok()).toBeTruthy()
  await page.goto('/')
  await page.evaluate(() => sessionStorage.setItem('agenthub:active-workflow', 'wf-bot-test'))
  await page.getByRole('button', { name: '编排', exact: true }).click()
  await expect(page.getByText('测试编排', { exact: true }).first()).toBeVisible()
  await page.getByTitle('点击重命名工作流').click()
  const name = page.locator('.workflow-canvas-root input').first()
  await name.fill('刚保存的编排')
  await name.press('Enter')
  await expect(page.getByRole('button', { name: '发布为 Bot' })).toHaveCount(0)
  await expect.poll(async () => (await (await request.get('/api/workflows/wf-bot-test/snapshot')).json()).workflow.name).toBe('刚保存的编排')
  await page.getByRole('button', { name: 'Bots', exact: true }).click()
  const bots = page.getByRole('region', { name: 'Bots' })
  await bots.getByRole('button', { name: /^Bots/ }).click()
  await bots.getByRole('button', { name: '新建 Bot' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Bot 名称').fill('编排助手')
  await dialog.getByRole('button', { name: '使用编排' }).click()
  await dialog.getByLabel('工作流编排').selectOption('wf-bot-test')
  await dialog.getByRole('button', { name: '创建 Bot', exact: true }).click()
  await expect(bots.getByText('编排助手', { exact: true })).toBeVisible()
  await expect(bots.getByText('编排 Bot')).toBeVisible()
  const result = await request.get('/api/conversations')
  const rows = (await result.json()).conversations as { title: string; workflowId: string; isBot: boolean }[]
  const bot = rows.find((row) => row.title === '编排助手')
  expect(bot?.isBot).toBe(true)
  expect(bot?.workflowId).toBeTruthy()
  expect(bot?.workflowId).not.toBe('wf-bot-test')
})

test('侧栏直接选择编排创建 Bot，普通会话仍独立显示', async ({ page, request }) => {
  const created = await request.post('/api/workflows', { data: {
    id: 'wf-sidebar', name: '侧栏编排', edges: [],
    nodes: [{ id: 'task', position: { x: 0, y: 0 }, data: {
      kind: 'agent', title: '检查', agentId: 'ag_e2e_mock',
    } }],
  } })
  expect(created.ok()).toBeTruthy()
  await page.goto('/')
  await page.getByRole('button', { name: 'Bots', exact: true }).click()
  const bots = page.getByRole('region', { name: 'Bots' })
  await bots.getByRole('button', { name: /^Bots/ }).click()
  await bots.getByRole('button', { name: '新建 Bot' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Bot 名称').fill('侧栏助手')
  await dialog.getByRole('button', { name: '使用编排' }).click()
  await dialog.getByLabel('工作流编排').selectOption('wf-sidebar')
  await dialog.getByRole('button', { name: '创建 Bot', exact: true }).click()
  await expect(bots.getByText('侧栏助手', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '对话', exact: true }).click()
  await page.getByRole('button', { name: '新建对话', exact: true }).click()
  await dialog.getByLabel('对话标题').fill('普通聊天')
  await dialog.getByLabel('工作流编排').selectOption('')
  await dialog.getByRole('button').filter({ hasText: 'E2E Mock' }).click()
  await dialog.getByRole('button', { name: '创建', exact: true }).click()
  await expect(dialog).toBeHidden()
  await expect(page.getByText('侧栏助手', { exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: 'Bots', exact: true }).click()
  await expect(bots.getByText('侧栏助手', { exact: true })).toBeVisible()
  await expect(bots.getByText('普通聊天')).toHaveCount(0)
})

test('从供应商目录搜索模型并将推理强度保存至 Bot', async ({ page, request }) => {
  await page.route('**/api/providers', (route) => route.fulfill({ json: {
    instances: [], externalCatalog: [{
      name: 'mock', displayName: 'Mock', driverKind: 'codex', agentId: 'ag_e2e_mock', providerInstanceId: null,
      snapshot: { models: [{ id: 'model-test', name: 'Model Test', effortLevels: ['low', 'medium', 'high'] }] },
    }],
  } }))
  await page.route('**/api/agents', async (route) => {
    const response = await route.fetch()
    const data = await response.json()
    for (const agent of data.agents) if (agent.id === 'ag_e2e_mock') agent.adapterName = 'external'
    await route.fulfill({ response, json: data })
  })
  await page.goto('/')
  await page.getByRole('button', { name: 'Bots', exact: true }).click()
  await page.getByRole('button', { name: '新建 Bot', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '新建 Bot' })
  await dialog.getByLabel('Bot 名称').fill('推理助手')
  await dialog.getByRole('button', { name: '选择智能体与模型' }).click()
  await page.getByLabel('搜索智能体和模型').fill('model-test')
  await page.getByRole('button', { name: 'Model Test', exact: true }).click()
  await page.getByRole('button', { name: '高', exact: true }).click()
  await page.screenshot({ path: 'test-results/bot-models.png', animations: 'disabled' })
  await page.getByRole('button', { name: '完成', exact: true }).click()
  await dialog.getByRole('button', { name: '创建 Bot', exact: true }).click()
  await expect(dialog).toBeHidden()
  const rows = (await (await request.get('/api/conversations')).json()).conversations
  const conv = rows.find((item: { title: string }) => item.title === '推理助手')
  expect(conv.runtimeOverrides?.agents?.ag_e2e_mock).toBeUndefined()
  const bots = (await (await request.get('/api/bots')).json()).bots
  const bot = bots.find((item: { name: string }) => item.name === '推理助手')
  expect(bot.modelId).toBe('model-test')
  expect(bot.reasoningEffort).toBe('high')
})

test('上传头像与关联本地项目，取消后不创建 Bot', async ({ page, request }) => {
  await page.goto('/')
  await page.getByRole('button', { name: 'Bots', exact: true }).click()
  await page.getByRole('button', { name: '新建 Bot', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '新建 Bot' })
  await dialog.getByLabel('Bot 名称').fill('头像测试')
  const image = await dialog.getByRole('button', { name: '更换头像' }).screenshot()
  await dialog.locator('input[type=file]').setInputFiles({ name: 'photo.png', mimeType: 'image/png', buffer: image })
  await expect(dialog.getByRole('img', { name: '自定义头像' })).toBeVisible()
  await dialog.getByRole('button', { name: '关联到项目' }).click()
  await page.getByText('打开本地目录…', { exact: true }).click()
  await page.getByLabel('本地目录路径').fill(process.cwd())
  await page.getByRole('button', { name: '选择此目录' }).click()
  await expect(dialog.getByTitle(process.cwd())).toBeVisible()
  await dialog.getByRole('button', { name: '取消' }).click()
  await expect(dialog).toBeHidden()
  const rows = (await (await request.get('/api/conversations')).json()).conversations
  expect(rows.some((row: { title: string }) => row.title === '头像测试')).toBe(false)
})


test('Bot 群聊按名字回复，画布仅在手动点选后各添加一个节点', async ({ page, request }) => {
  for (const title of ['小编辑', '小作者']) {
    const res = await request.post('/api/conversations', { data: {
      isBot: true, title, mode: 'single', agentIds: ['ag_e2e_mock'], botProfile: { purpose: title + '的职责' },
    } })
    expect(res.ok()).toBeTruthy()
  }
  const created = await request.post('/api/workflows', { data: {
    id: 'wf-manual-bots', name: '手动添加', nodes: [], edges: [],
  } })
  expect(created.ok()).toBeTruthy()
  await page.goto('/')
  await page.evaluate(() => sessionStorage.setItem('agenthub:active-workflow', 'wf-manual-bots'))
  await expect(page.getByRole('region', { name: 'Bots' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Bots', exact: true }).click()
  await page.getByRole('button', { name: '新建 Bot 群聊' }).click()
  const dialog = page.getByRole('dialog', { name: '新建 Bot 群聊' })
  await dialog.getByLabel('群聊名称').fill('文字组')
  await dialog.getByLabel('小编辑').check()
  await dialog.getByLabel('小作者').check()
  await dialog.getByRole('button', { name: '创建群聊' }).click()
  await expect(page.getByRole('region', { name: 'Bot 群聊' }).getByText('文字组')).toBeVisible()
  const input = page.getByTestId('composer-input')
  await input.fill('请分别打招呼')
  await input.press('Enter')
  await expect(page.getByTitle('提及 小作者')).toBeVisible()
  await expect(page.getByTitle('提及 小编辑')).toBeVisible()
  await expect(input).toHaveAttribute('placeholder', /发送到群聊/)
  await input.fill('@小编')
  await page.getByRole('option', { name: /小编辑/ }).click()
  await expect(input).toHaveValue('@小编辑 ')
  await input.press('Enter')
  await expect(page.getByTitle('提及 小编辑')).toHaveCount(2)
  await expect(page.getByTitle('提及 小作者')).toHaveCount(1)
  await page.getByRole('button', { name: '编排', exact: true }).click()
  await expect(page.getByText('手动添加', { exact: true }).first()).toBeVisible()
  const nodes = page.locator('.react-flow__node')
  const picker = page.getByRole('button', { name: '选择 Bots', exact: true })
  await picker.click()
  await expect(nodes).toHaveCount(0)
  await page.screenshot({ path: 'test-results/workflow-bot-picker.png', animations: 'disabled' })
  await page.getByRole('button', { name: '群聊', exact: true }).click()
  await expect(page.getByRole('button', { name: '添加单个 Bot节点 小作者' })).toHaveCount(0)
  await page.getByPlaceholder('搜索 Bot、群聊或成员').fill('小编辑')
  await page.getByRole('button', { name: '添加群聊节点 文字组' }).click()
  await expect(nodes).toHaveCount(1)
  await expect(nodes.first()).toContainText('小编辑、小作者')
  await picker.click()
  await page.getByRole('button', { name: '添加单个 Bot节点 小作者' }).click()
  await expect(nodes).toHaveCount(2)
  await expect.poll(async () => {
    const res = await request.get('/api/workflows/wf-manual-bots/snapshot')
    const snapshot = await res.json()
    return snapshot.workflow?.nodes?.map((n: { data: { kind: string } }) => n.data.kind)
  }).toEqual(['bot', 'bot'])
  await page.reload()
  await page.getByRole('button', { name: '编排', exact: true }).click()
  await expect(nodes).toHaveCount(2)
  await expect(nodes.filter({ hasText: '文字组' })).toHaveCount(1)
})

test('Bot 多聊天、独立改名、设置冲突草稿保留与画布去重换源', async ({ page, request }) => {
  const created = await request.post('/api/bots', { data: {
    name: 'review',
    avatar: 'fox',
    purpose: '先列出阻塞发布的问题。',
    agentId: 'ag_e2e_mock',
  } })
  expect(created.ok()).toBeTruthy()
  const { botId } = await created.json()

  const second = await request.post('/api/bots', { data: {
    name: 'writer',
    avatar: 'owl',
    purpose: '负责整理发布说明。',
    agentId: 'ag_e2e_mock',
  } })
  expect(second.ok()).toBeTruthy()

  await page.goto('/')
  await page.getByRole('button', { name: 'Bots', exact: true }).click()
  const bots = page.getByRole('region', { name: 'Bots' })
  await expect(bots.getByText('review', { exact: true })).toBeVisible()

  // 为 review 开新聊天
  await bots.getByText('review', { exact: true }).click()
  await bots.getByRole('button', { name: '为 review 新建聊天' }).click()
  await expect(bots.getByText('新聊天 1')).toBeVisible()

  // 打开 Bot 设置，模拟并发冲突后草稿保留
  await page.getByRole('button', { name: 'Bot 设置' }).click()
  const settings = page.getByRole('dialog', { name: /Bot 设置/ })
  await settings.getByRole('tab', { name: '身份与工作方式' }).click()
  const soulBox = settings.getByLabel('身份与工作方式正文')
  await soulBox.fill('本地草稿：按风险排序并标注文件行号')

  // 另一个窗口先更新了 SOUL.md，造成版本冲突
  const externalPut = await request.put(`/api/bots/${botId}/soul`, { data: {
    expectedRevision: 1,
    content: '另一窗口保存的职责版本',
  } })
  expect(externalPut.ok()).toBeTruthy()

  await settings.getByRole('button', { name: '保存身份与工作方式' }).click()
  await expect(settings.getByText(/检测到版本冲突/)).toBeVisible()
  await expect(soulBox).toHaveValue('本地草稿：按风险排序并标注文件行号')
  await settings.getByRole('button', { name: /保留当前草稿并基于 v2 重试/ }).click()
  await settings.getByRole('button', { name: '保存身份与工作方式' }).click()
  await expect(settings.getByText(/身份与工作方式已保存/)).toBeVisible()

  // 切换到长期记忆页签并保存一条偏好
  await settings.getByRole('tab', { name: '长期记忆' }).click()
  await settings.getByLabel('新增长期记忆条目').fill('团队将阻塞发布的问题标记为 P0。')
  await settings.getByRole('button', { name: '添加', exact: true }).click()
  await settings.getByRole('button', { name: '保存长期记忆' }).click()
  await expect(settings.getByText('长期记忆已保存')).toBeVisible()
  await settings.screenshot({ path: 'test-results/bot-settings-memory.png', animations: 'disabled' })
  await settings.getByRole('button', { name: 'Close' }).click()
  await expect(settings).toBeHidden()

  // 打开编排画布：review 有 2 条聊天但在「选择 Bots」中只出现 1 次
  const wfRes = await request.post('/api/workflows', { data: {
    id: 'wf-dedup-bots', name: '去重换源', nodes: [], edges: [],
  } })
  expect(wfRes.ok()).toBeTruthy()
  await page.evaluate(() => sessionStorage.setItem('agenthub:active-workflow', 'wf-dedup-bots'))
  await page.getByRole('button', { name: '编排', exact: true }).click()
  await expect(page.getByText('去重换源', { exact: true }).first()).toBeVisible()
  await page.getByRole('button', { name: '选择 Bots', exact: true }).click()
  await expect(page.getByRole('button', { name: '添加单个 Bot节点 review' })).toHaveCount(1)
  await page.getByRole('button', { name: '添加单个 Bot节点 review' }).click()
  const nodes = page.locator('.react-flow__node')
  await expect(nodes).toHaveCount(1)
})

test('记到 Bot 预览取消无副作用，确认保存后持久生效', async ({ page, request }) => {
  const b1 = await (await request.post('/api/bots', { data: {
    name: 'review', purpose: '代码审查', agentId: 'ag_e2e_mock',
  } })).json()
  const b2 = await (await request.post('/api/bots', { data: {
    name: 'writer', purpose: '文档整理', agentId: 'ag_e2e_mock',
  } })).json()
  const grp = await (await request.post('/api/conversations/bot-groups', { data: {
    title: '发布检查', botIds: [b1.botId, b2.botId], defaultBotId: b1.botId,
  } })).json()

  await page.goto('/')
  await page.getByRole('button', { name: 'Bots', exact: true }).click()
  await page.getByRole('region', { name: 'Bot 群聊' }).getByText('发布检查').click()

  const input = page.getByTestId('composer-input')
  await input.fill('审查意见按风险排序')
  await input.press('Enter')
  await expect(page.locator('[data-role="user"]').first()).toContainText('审查意见按风险排序')

  // 点「记到 Bot」后取消 -> 记忆保持为空
  await page.locator('[data-role="user"]').first().getByRole('button', { name: '记到 Bot' }).click({ force: true })
  const saveDialog = page.getByRole('dialog', { name: '记到 Bot 长期记忆' })
  await expect(saveDialog.getByRole('button', { name: '确认保存到记忆' })).toBeDisabled()
  await saveDialog.getByRole('button', { name: '取消' }).click()
  await expect(saveDialog).toBeHidden()
  const memAfterCancel = await (await request.get(`/api/bots/${b1.botId}/memory`)).json()
  expect(memAfterCancel.entries).toEqual([])

  // 再次打开，显式选择 review 并确认保存
  await page.locator('[data-role="user"]').first().getByRole('button', { name: '记到 Bot' }).click({ force: true })
  await saveDialog.getByLabel('选择目标 Bot').selectOption(b1.botId)
  await saveDialog.getByRole('button', { name: '确认保存到记忆' }).click()
  await expect(saveDialog).toBeHidden()
  const memAfterSave = await (await request.get(`/api/bots/${b1.botId}/memory`)).json()
  expect(memAfterSave.entries.some((line: string) => line.includes('审查意见按风险排序'))).toBe(true)
  expect(grp.conversation.id).toBeTruthy()
})
