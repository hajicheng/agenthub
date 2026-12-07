import { expect, test, type Page, type WebSocketRoute } from '@playwright/test'

const MOCK_AGENT = 'E2E Mock'

async function createSingleChat(page: Page) {
  await page.goto('/')
  await page.getByRole('button', { name: '新建对话' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button').filter({ hasText: MOCK_AGENT }).first().click()
  await expect(dialog.getByText(/将创建单聊/)).toBeVisible()
  await dialog.getByRole('button', { name: '创建' }).click()
  await expect(dialog).toBeHidden()
}

const lastCompleteAgentMsg = (page: Page) =>
  page.locator('[data-role="agent"][data-status="complete"]').last()

test('单聊：发「你好」→ mock 流式回复 → 完成', async ({ page }) => {
  await createSingleChat(page)
  const input = page.getByTestId('composer-input')
  await input.fill('你好')
  await input.press('Enter')

  const msg = lastCompleteAgentMsg(page)
  await expect(msg).toBeVisible({ timeout: 30_000 })
  await expect(msg).toContainText('我是 Mock Agent')
})

test('单聊：发「写代码」→ 回复含代码块', async ({ page }) => {
  await createSingleChat(page)
  const input = page.getByTestId('composer-input')
  await input.fill('写代码')
  await input.press('Enter')

  const msg = lastCompleteAgentMsg(page)
  await expect(msg).toBeVisible({ timeout: 30_000 })
  await expect(msg).toContainText('React 计数器')
  await expect(msg.locator('pre')).toBeVisible()
})

test('单聊：重新生成最后一条回复', async ({ page }) => {
  await createSingleChat(page)
  const input = page.getByTestId('composer-input')
  await input.fill('你好')
  await input.press('Enter')
  await expect(lastCompleteAgentMsg(page)).toBeVisible({ timeout: 30_000 })

  const msg = lastCompleteAgentMsg(page)
  await msg.hover()
  await msg.getByTitle(/重新生成/).click()

  await expect(lastCompleteAgentMsg(page)).toContainText('我是 Mock Agent', { timeout: 30_000 })
})

test('全局事件连接重连时，游标失效触发聊天快照恢复', async ({ page }) => {
  const firstSocket = Promise.withResolvers<WebSocketRoute>()
  let invalidateCursor = false
  await page.routeWebSocket(/\/api\/ws\/events$/, (route) => {
    const server = route.connectToServer()
    if (!invalidateCursor) firstSocket.resolve(route)
    route.onMessage((message) => {
      if (invalidateCursor && typeof message === 'string') {
        const frame = JSON.parse(message)
        if (frame.method === 'init') {
          server.send(JSON.stringify({ ...frame, data: { lastEventId: 'previousboot-1' } }))
          return
        }
      }
      server.send(message)
    })
  })
  await createSingleChat(page)
  const input = page.getByTestId('composer-input')
  await input.fill('你好')
  await input.press('Enter')
  await expect(lastCompleteAgentMsg(page)).toContainText('我是 Mock Agent')

  const snapshot = page.waitForResponse((response) => response.ok() && response.request().method() === 'GET'
    && /\/api\/conversations\/[^/]+\/messages$/.test(new URL(response.url()).pathname))
  invalidateCursor = true
  await (await firstSocket.promise).close({ code: 1001 })
  await snapshot
  await expect(page.getByText('已连接', { exact: true })).toBeVisible()
  await expect(lastCompleteAgentMsg(page)).toContainText('我是 Mock Agent')

  await input.fill('写代码')
  await input.press('Enter')
  await expect(lastCompleteAgentMsg(page)).toContainText('React 计数器')
})
