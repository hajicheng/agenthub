import { expect, test } from '@playwright/test'

test('连续消息操作栏不遮挡正文，复制权限被拒绝时给出提示', async ({ page, request }) => {
  const title = '分组测试 ' + Date.now()
  const created = await request.post('/api/conversations', {
    data: { title, mode: 'group', agentIds: ['ag_orchestrator', 'ag_e2e_mock', 'ag_pm'] },
  })
  const { conversation } = await created.json()
  await page.route('**/api/conversations/' + conversation.id + '/messages', async route => {
    const response = await route.fetch()
    const messages = ['user', 'user', 'agent', 'agent', 'agent'].map((role, i) => ({
      id: 'group-' + i, conversationId: conversation.id, role, agentId: role === 'agent' ? 'ag_pm' : null,
      parts: [{ type: 'text', content: '内容 ' + i }], status: 'complete', mentionedAgentIds: [],
      parentMessageId: null, runId: null, usage: null, createdAt: 1000 + i,
    }))
    await route.fulfill({ response, json: { ...await response.json(), messages } })
  })
  await page.goto('/')
  await page.locator('aside').getByText(title, { exact: true }).click()
  for (const i of [0, 2, 3]) {
    const row = page.locator('#message-group-' + i)
    await row.hover()
    const content = await row.locator('[data-selection-target="message"]').boundingBox()
    const action = await row.getByTitle('复制正文').boundingBox()
    expect(action!.y).toBeGreaterThanOrEqual(content!.y + content!.height)
  }
  await page.evaluate(() => Object.defineProperty(navigator, 'clipboard', { value: undefined }))
  await page.locator('#message-group-3').getByTitle('复制正文').click()
  await expect(page.getByText('复制失败', { exact: true })).toBeVisible()
})

test('图片选择、粘贴、拖放、纯图和图文发送及灯箱', async ({ page }, testInfo) => {
  await page.goto('/')
  await page.getByRole('button', { name: '新建对话' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('button').filter({ hasText: 'E2E Mock' }).first().click()
  await dialog.getByRole('button', { name: '创建' }).click()
  const input = page.getByTestId('composer-input')
  const stack = page.locator('[data-composer-stack]')
  await expect.configure({ soft: true }).poll(() => stack.evaluate(el =>
    getComputedStyle(el.parentElement!).getPropertyValue('--composer-inset') === (el as HTMLElement).offsetHeight + 'px'
  ), { timeout: 1500 }).toBe(true)
  const png = await page.evaluate(() => {
    const canvas = document.createElement('canvas')
    canvas.width = 2400
    canvas.height = 900
    const ctx = canvas.getContext('2d')!
    ctx.fillStyle = '#125d81'
    ctx.fillRect(0, 0, canvas.width, canvas.height)
    return canvas.toDataURL().split(',')[1]
  })
  await page.route('**/api/conversations/*/attachments', route =>
    route.fulfill({ status: 400, json: { error: '模拟上传失败' } }), { times: 1 })
  await page.locator('main input[type=file]').first().setInputFiles({
    name: 'first.png', mimeType: 'image/png', buffer: Buffer.from(png, 'base64'),
  })
  const send = page.getByTestId('composer-send')
  await expect(send).toBeDisabled()
  await page.getByRole('button', { name: '重试', exact: true }).click()
  await expect(send).toBeEnabled()
  await page.locator('main button[title="first.png"]').click()
  const preview = page.getByRole('dialog', { name: '图片预览' })
  await expect(preview).toBeVisible()
  await expect.poll(() => preview.locator('img').evaluate(el => (el as HTMLImageElement).naturalWidth)).toBe(2048)
  await preview.getByText('100%', { exact: true }).click()
  const photo = preview.locator('img')
  await expect(photo).toHaveJSProperty('width', 2048)
  await photo.dispatchEvent('wheel', { deltaY: 100 })
  await expect.soft(photo).toHaveJSProperty('width', 2048, { timeout: 1000 })
  expect.soft(await photo.evaluate(el => !el.dispatchEvent(new WheelEvent('wheel', {
    bubbles: true, cancelable: true, ctrlKey: true, deltaY: 100,
  })))).toBe(true)
  await expect.configure({ soft: true }).poll(() => photo.evaluate(el => el.clientWidth)).toBeLessThan(2048)
  await page.keyboard.press('Escape')
  await send.click()
  const responses = page.locator('[data-role=agent][data-status=complete]')
  await expect(responses).toHaveCount(1)
  await input.evaluate(async el => {
    const blob = await new Promise<Blob>(resolve => document.createElement('canvas').toBlob(b => resolve(b!)))
    for (const action of ['paste', 'drop']) {
      const data = new DataTransfer()
      data.items.add(new File([blob], action === 'paste' ? 'image.png' : 'drop.png', { type: 'image/png' }))
      el.dispatchEvent(action === 'paste' ? new ClipboardEvent(action, { clipboardData: data, bubbles: true }) :
        new DragEvent(action, { dataTransfer: data, bubbles: true }))
    }
  })
  await input.fill('请看这两张图')
  await expect(page.locator('main button[title^="pasted-"]')).toHaveCount(1)
  await send.click()
  await expect(responses).toHaveCount(2)
  const viewport = page.locator('.topbar-scroll-fade [data-slot="scroll-area-viewport"]')
  await expect(viewport).toHaveCSS('mask-image', /linear-gradient/)
  await expect(page.locator('.topbar-scroll-fade')).toHaveCSS('mask-image', 'none')
  await expect(viewport.locator('[data-slot="scroll-area-scrollbar"]')).toHaveCount(0)
  const row = page.locator('[data-role=user]').last()
  await expect(row.locator('img')).toHaveCount(2)
  await row.locator('img').first().click()
  await page.keyboard.press('ArrowRight')
  await expect(preview).toContainText('2 / 2')
  await page.getByTitle('放大', { exact: true }).click()
  await page.keyboard.press('Escape')
  await expect(preview).toBeHidden()
  for (const width of [1440, 1280, 390]) {
    await page.setViewportSize({ width, height: 850 })
    for (const dark of [true, false]) {
      await page.evaluate(value => document.documentElement.classList.toggle('dark', value), dark)
      await expect.poll(() => row.evaluate(el => el.scrollWidth <= el.clientWidth + 1 &&
        document.documentElement.scrollWidth <= innerWidth)).toBe(true)
      await page.screenshot({ path: testInfo.outputPath(width + (dark ? '-dark.png' : '-light.png')) })
    }
  }
})
