import { createServer } from 'node:http'
import type { AddressInfo } from 'node:net'

import { expect, test, type APIRequestContext, type Page } from '@playwright/test'

type Turn = string | { command: string }

async function provider(turns: Turn[], holdFirst = false) {
  let index = 0
  const server = createServer(async (request, response) => {
    for await (const chunk of request) void chunk
    const current = index++
    const turn = turns[current]
    if (turn === undefined) { response.writeHead(500).end('Unexpected turn'); return }
    const delta = typeof turn === 'string' ? { content: turn } : { tool_calls: [{
      index: 0, id: `long_call_${current}`, type: 'function',
      function: { name: 'bash', arguments: JSON.stringify(turn) },
    }] }
    response.writeHead(200, { 'content-type': 'text/event-stream' })
    response.write(`data: ${JSON.stringify({ id: `turn_${current}`, model: 'long-tools-test',
      choices: [{ index: 0, delta, finish_reason: typeof turn === 'string' ? 'stop' : 'tool_calls' }] })}\n\n`)
    if (!holdFirst || current !== 0) response.end('data: [DONE]\n\n')
  })
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve))
  return { baseUrl: `http://127.0.0.1:${(server.address() as AddressInfo).port}/v1`,
    close: () => new Promise<void>((resolve) => { server.close(() => resolve()); server.closeAllConnections() }) }
}

async function openChat(page: Page, request: APIRequestContext, baseUrl: string, title: string) {
  const agentResponse = await request.post('/api/agents', { data: { name: title, avatar: '🤖', description: 'Long tool test',
    capabilities: [], systemPrompt: 'Follow the test script', adapterName: 'custom', modelProvider: 'openai-compatible',
    modelId: 'long-tools-test', apiKey: 'local-test', apiBaseUrl: baseUrl, toolNames: ['bash', 'list_background_tasks', 'cancel_background_task'] } })
  expect(agentResponse.ok()).toBeTruthy()
  const { agent } = await agentResponse.json()
  const created = await request.post('/api/conversations', { data: { title, mode: 'single', agentIds: [agent.id] } })
  const { conversation } = await created.json()
  const url = `/api/conversations/${conversation.id}`
  await request.patch(url, { data: { approvalMode: 'full' } })
  await page.goto('/')
  await page.getByText(title, { exact: true }).first().click()
  await expect(page.getByTestId('composer-input')).toBeVisible()
  return url
}

async function send(page: Page, content: string) {
  await page.getByTestId('composer-input').fill(content)
  await page.getByTestId('composer-input').press('Enter')
}

const command = process.platform === 'win32'
  ? '1..60 | ForEach-Object { Write-Output "line$_"; Start-Sleep -Milliseconds 500 }'
  : 'for i in $(seq 1 60); do echo "line$i"; sleep 0.5; done'

test('暂停后刷新仍保留半截回复，并可原地继续执行', async ({ page, request }) => {
  const model = await provider(['暂停前的最后几个字', '原地恢复完成'], true)
  try {
    await openChat(page, request, model.baseUrl, 'Pause durable stream')
    await send(page, '开始运行')
    await expect(page.getByText('暂停前的最后几个字')).toBeVisible()
    await page.getByRole('button', { name: '暂停运行', exact: true }).click()
    await expect(page.getByText('⏸ 运行已暂停', { exact: true })).toBeVisible()
    await page.reload()
    await page.getByText('Pause durable stream', { exact: true }).first().click()
    await expect(page.getByText('暂停前的最后几个字')).toBeVisible()
    await page.getByRole('button', { name: '继续执行', exact: true }).click()
    await expect(page.getByText('原地恢复完成')).toBeVisible()
    await expect(page.getByText('⏸ 运行已暂停', { exact: true })).toHaveCount(0)
  } finally { await model.close() }
})

test('Bash 实时输出、中止和刷新后日志保留', async ({ page, request }) => {
  const model = await provider([{ command }])
  try {
    await openChat(page, request, model.baseUrl, 'Stop streaming command')
    await send(page, '执行长命令')
    await expect(page.getByTestId('live-tool-output')).toContainText('line3')
    await page.reload()
    await page.getByText('Stop streaming command', { exact: true }).first().click()
    await expect(page.getByTestId('live-tool-output')).toContainText('line3')
    await page.getByTestId('composer-abort').click()
    await expect(page.getByText('已由用户中止', { exact: true })).toBeVisible()
    await page.reload()
    await page.getByText('Stop streaming command', { exact: true }).first().click()
    await expect(page.getByText('已由用户中止', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: '查看完整日志', exact: true }).click()
    await expect(page.getByRole('dialog').locator('pre')).toContainText('line3')
  } finally { await model.close() }
})

test('长命令转后台后聊天可用，抽屉独立取消并查看日志', async ({ page, request }) => {
  const model = await provider([{ command }, '主聊天仍然可用'])
  try {
    await openChat(page, request, model.baseUrl, 'Background command lifecycle')
    await send(page, '启动后台任务')
    await expect(page.getByTestId('live-tool-output')).toContainText('line1')
    await page.getByRole('button', { name: '转后台运行', exact: true }).click()
    await expect(page.getByText('已转后台运行', { exact: true })).toBeVisible()
    await send(page, '继续聊天')
    await expect(page.getByText('主聊天仍然可用')).toBeVisible()
    await page.getByRole('button', { name: '后台任务', exact: true }).click()
    await page.getByRole('button', { name: '查看日志', exact: true }).click()
    await expect(page.getByRole('dialog').locator('pre')).toContainText('line1')
    await page.getByRole('button', { name: '取消任务', exact: true }).click()
    await expect(page.getByRole('dialog').getByText(/已取消/)).toBeVisible()
  } finally { await model.close() }
})

test('重新生成中途取消还原原回复', async ({ page, request }) => {
  const model = await provider(['原始完整回复'])
  const replacement = await provider(['重生成中的半截回复'], true)
  try {
    const url = await openChat(page, request, model.baseUrl, 'Regenerate rollback')
    await send(page, '原始问题')
    await expect(page.getByText('原始完整回复')).toBeVisible()
    const conversation = (await (await request.get('/api/conversations')).json()).conversations.find((item: { id: string }) => url.endsWith(item.id))
    await request.patch(`/api/agents/${conversation.agentIds[0]}`, { data: { apiBaseUrl: replacement.baseUrl } })
    await request.post(`${url}/regenerate`)
    await expect(page.getByText('重生成中的半截回复')).toBeVisible()
    await page.getByRole('button', { name: '取消并还原', exact: true }).click()
    await expect(page.getByText('原始完整回复')).toBeVisible()
    await expect(page.getByText('重生成中的半截回复')).toHaveCount(0)
  } finally { await model.close(); await replacement.close() }
})
