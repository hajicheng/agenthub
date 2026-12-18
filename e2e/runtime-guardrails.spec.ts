import { createServer } from 'node:http'
import type { AddressInfo } from 'node:net'
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'

type ScriptedTurn = string | Array<{ name: string; args: Record<string, unknown> }>

async function scriptedProvider(turns: ScriptedTurn[], { holdFirst = false } = {}) {
  const requests: Array<{ messages: Array<{ role: string; content: unknown }>; tools?: unknown[] }> = []
  const server = createServer(async (request, response) => {
    const body = []
    for await (const chunk of request) body.push(chunk)
    requests.push(JSON.parse(Buffer.concat(body).toString()))
    const index = requests.length - 1
    const turn = turns[index]
    if (turn === undefined) {
      response.writeHead(500).end('Unexpected model request')
      return
    }
    const calls = typeof turn === 'string' ? [] : turn.map(({ name, args }, i) => ({
      index: i, id: `call_${index}_${i}`, type: 'function',
      function: { name, arguments: JSON.stringify(args) },
    }))
    const delta = typeof turn === 'string' ? { content: turn } : { tool_calls: calls }
    response.writeHead(200, { 'content-type': 'text/event-stream' })
    response.write(`data: ${JSON.stringify({
      id: `turn_${index}`, model: 'runtime-e2e', object: 'chat.completion.chunk',
      choices: [{ index: 0, delta, finish_reason: calls.length ? 'tool_calls' : 'stop' }],
      usage: { prompt_tokens: 100, completion_tokens: 20, total_tokens: 120 },
    })}\n\n`)
    if (!holdFirst || index !== 0) response.end('data: [DONE]\n\n')
  })
  await new Promise<void>((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  return {
    baseUrl: `http://127.0.0.1:${(server.address() as AddressInfo).port}/v1`,
    requests,
    close: () => new Promise<void>((resolve) => {
      server.close(() => resolve())
      server.closeAllConnections()
    }),
  }
}

async function openRunChat(page: Page, request: APIRequestContext, baseUrl: string, title: string) {
  const agentResponse = await request.post('/api/agents', { data: {
    name: title, avatar: '🤖', description: 'Scripted runtime test', capabilities: [],
    systemPrompt: 'Execute the provider test script.', adapterName: 'custom',
    modelProvider: 'openai-compatible', modelId: 'runtime-e2e', apiKey: 'local-test-key',
    apiBaseUrl: baseUrl, toolNames: ['fs_read', 'fs_write', 'fs_list'],
  } })
  expect(agentResponse.ok(), await agentResponse.text()).toBeTruthy()
  const { agent } = await agentResponse.json()
  const created = await request.post('/api/conversations', { data: { mode: 'single', agentIds: [agent.id], title } })
  expect(created.ok(), await created.text()).toBeTruthy()
  const { conversation } = await created.json()
  await page.goto('/')
  await page.getByText(title, { exact: true }).first().click()
  await expect(page.getByTestId('composer-input')).toBeVisible()
  return `/api/conversations/${conversation.id}`
}

async function send(page: Page, text: string) {
  const composer = page.getByTestId('composer-input')
  await composer.fill(text)
  await composer.press('Enter')
}

async function chooseQueueMode(page: Page, label: RegExp) {
  await page.getByRole('button', { name: '运行中发送方式' }).click()
  await page.getByRole('menuitemradio', { name: label }).click()
  await expect(page.getByRole('menu', { name: '运行中发送方式' })).toBeHidden()
}

test('绑定会话切回编排时仍可中止普通对话并阻止并发发送', async ({ page, request }) => {
  test.setTimeout(120_000)
  const model = await scriptedProvider(['Streaming chat'], { holdFirst: true })
  try {
    const url = await openRunChat(page, request, model.baseUrl, 'Switch dispatch mode')
    const id = `wf-switch-${Date.now()}`
    const nodes = [{ id: 'agent', position: { x: 0, y: 0 }, data: { kind: 'agent', title: 'Mock', agentId: 'ag_e2e_mock' } }]
    expect((await request.post('/api/workflows', { data: { id, name: '切换测试', nodes, edges: [] } })).ok()).toBeTruthy()
    expect((await request.put(`${url}/workflow`, { data: { workflowId: id } })).ok()).toBeTruthy()
    await page.getByRole('button', { name: '编排: 切换测试' }).click()
    await page.getByRole('menuitemradio', { name: /普通对话/ }).click()
    await send(page, 'Start chat')
    await expect(page.getByText('Streaming chat')).toBeVisible()
    await page.getByRole('button', { name: '普通对话', exact: true }).click()
    await page.getByRole('menuitemradio', { name: /按编排执行/ }).click()
    await send(page, '@E2E Mock change agent')
    await expect(page.getByText('请先等待或停止当前回复后再 @ 其他 Agent')).toBeVisible()
    await expect(page.getByTestId('composer-input')).toHaveValue('@E2E Mock change agent')
    await send(page, 'Next workflow')
    await expect(page.getByTestId('composer-input')).toHaveValue('Next workflow')
    await expect(page.getByTestId('composer-send')).toBeDisabled()
    await expect(page.getByRole('button', { name: '暂停运行' })).toBeVisible()
    await page.getByTestId('composer-abort').click()
    await expect(page.getByTestId('composer-send')).toBeEnabled()
  } finally {
    await model.close()
  }
})

test('纯流式回复时直接发送会打断，并保留半截回复', async ({ page, request }) => {
  const model = await scriptedProvider(['Partial reply before interruption', 'Reply for the new turn'], { holdFirst: true })
  try {
    await openRunChat(page, request, model.baseUrl, 'Interrupt streaming reply')
    await send(page, 'Start streaming')
    await expect(page.getByText('Partial reply before interruption')).toBeVisible()
    await expect(page.getByTestId('composer-input')).toHaveAttribute('placeholder', '输入可直接打断当前回复')
    await expect(page.getByRole('button', { name: '运行中发送方式' })).toHaveCount(0)
    await send(page, 'Change the question')
    await expect(page.getByText('Reply for the new turn')).toBeVisible()
    await expect(page.locator('[data-status="aborted"]').getByText('Partial reply before interruption')).toBeVisible()
    expect(model.requests[1].messages.at(-1)?.content).toBe('Change the question')
  } finally {
    await model.close()
  }
})

test('等待发送回执时可以继续输入，中文选词不会提交', async ({ page, request }) => {
  const model = await scriptedProvider([
    [{ name: 'fs_write', args: { path: 'waiting.txt', content: 'hold the run' } }],
  ])
  let releaseQueue = () => {}
  const responseGate = new Promise<void>((resolve) => { releaseQueue = resolve })
  let queuedRequests = 0
  try {
    const conversation = await openRunChat(page, request, model.baseUrl, 'Consecutive composer drafts')
    await send(page, 'Start the run')
    await expect(page.getByText(/待审批 · fs_write/)).toBeVisible()
    const menu = page.getByRole('button', { name: '运行中发送方式' })
    await expect(menu).toContainText('排队执行')
    await chooseQueueMode(page, /调整当前任务/)
    await page.route(`**${conversation}/runs/*/queue`, async (route) => {
      if (route.request().method() === 'POST') {
        queuedRequests += 1
        await responseGate
      }
      await route.continue()
    })

    const composer = page.getByTestId('composer-input')
    await composer.fill('第一条插话')
    const allowed = await composer.evaluate((element) => element.dispatchEvent(new KeyboardEvent('keydown', {
      key: 'Enter', isComposing: true, bubbles: true, cancelable: true,
    })))
    expect(allowed).toBe(true)
    await expect(composer).toHaveValue('第一条插话')
    await composer.press('Enter')
    await expect.poll(() => queuedRequests).toBe(1)
    await expect(composer).toBeEditable()
    await expect(composer).toBeEmpty()
    await composer.pressSequentially('second draft')

    releaseQueue()
    await expect(page.getByRole('region', { name: '运行队列' }).getByText('第一条插话')).toBeVisible()
    await expect(composer).toHaveValue('second draft')
    await expect(page.getByTestId('composer-send')).toBeEnabled()
    await page.getByTestId('composer-abort').click()
  } finally {
    releaseQueue()
    await model.close()
  }
})

test('编辑审批参数，并在工具批次后插话和顺延排队', async ({ page, request }) => {
  const model = await scriptedProvider([
    [{ name: 'fs_write', args: { path: 'result.txt', content: 'initial' } }],
    'Steered outcome',
    'Follow-up outcome',
  ])
  try {
    const conversation = await openRunChat(page, request, model.baseUrl, 'Runtime approvals')
    await page.getByRole('button', { name: '工具审批模式' }).click()
    await expect(page.getByRole('menuitemradio', { name: /逐项询问/ })).toHaveAttribute('aria-checked', 'true')
    await expect(page.getByRole('menuitemradio', { name: /完全访问/ })).toBeVisible()
    await expect(page.getByRole('menuitem', { name: '撤销本会话授权' })).toBeVisible()
    await page.keyboard.press('Escape')
    await send(page, 'Write the proposed file')
    await expect(page.getByText(/待审批 · fs_write/)).toBeVisible()
    await chooseQueueMode(page, /调整当前任务/)
    await send(page, 'Steering request')
    const queue = page.getByRole('region', { name: '运行队列' })
    await expect(queue.getByText('Steering request')).toBeVisible()
    await chooseQueueMode(page, /排队执行/)
    await send(page, 'Follow-up request')
    await expect(queue.getByText('Follow-up request')).toBeVisible()
    await page.reload()
    await page.getByText('Runtime approvals', { exact: true }).first().click()
    await page.getByRole('button', { name: '详情与编辑' }).click()
    await page.getByLabel('工具参数（JSON）').fill(JSON.stringify({ path: 'result.txt', content: 'edited' }))
    await page.getByRole('checkbox', { name: '记住本会话的这项操作' }).check()
    await page.getByRole('button', { name: '保存参数并批准' }).click()
    await expect(page.getByText('Follow-up outcome')).toBeVisible()
    expect(model.requests[1].messages.slice(-2).map((m) => m.role)).toEqual(['tool', 'user'])
    expect(model.requests[1].messages.at(-1)?.content).toBe('Steering request')
    expect(model.requests[2].messages.at(-1)?.content).toBe('Follow-up request')
    const grants = await request.get(`${conversation}/approval-grants`)
    expect((await grants.json()).grants).toHaveLength(1)
  } finally {
    await model.close()
  }
})

for (const kind of ['loop', 'budget'] as const) {
  test(`运行达到 ${kind} 上限后只总结，不执行后续工具`, async ({ page, request }) => {
    const read = [{ name: 'fs_read', args: { path: 'missing.txt' } }]
    const write = { name: 'fs_write', args: { path: 'blocked.txt', content: 'must not be written' } }
    const turns = kind === 'loop' ? [...Array.from({ length: 4 }, () => read), [...read, write]] : [[write]]
    const model = await scriptedProvider([...turns, 'Runtime final summary'])
    try {
      const conversation = await openRunChat(page, request, model.baseUrl, `Runtime ${kind}`)
      await request.patch(conversation, { data: { approvalMode: 'full', ...(kind === 'budget' ? { runTokenBudget: 100 } : {}) } })
      await send(page, 'Run the scripted tools')
      await expect(page.getByText(kind === 'loop' ? /重复工具调用达到上限/ : /Token 预算已用完/)).toBeVisible()
      await expect(page.getByText('Runtime final summary')).toBeVisible()
      expect(model.requests.at(-1)?.tools).toBeUndefined()
      expect(JSON.stringify(model.requests.at(-1))).not.toContain('blocked.txt')
    } finally {
      await model.close()
    }
  })
}

test('中止待审批工具后，下次请求修复悬空工具调用', async ({ page, request }) => {
  const model = await scriptedProvider([
    [{ name: 'fs_write', args: { path: 'interrupt.txt', content: 'planned' } }],
    'History repaired',
  ])
  try {
    await openRunChat(page, request, model.baseUrl, 'Runtime interrupted history')
    await send(page, 'Propose the file')
    await expect(page.getByText(/待审批 · fs_write/)).toBeVisible()
    await page.getByTestId('composer-abort').click()
    await expect(page.getByTestId('composer-abort')).toBeHidden()
    await send(page, 'Continue after the stop')
    await expect(page.getByText('已修复中断的工具调用记录。')).toBeVisible()
    await expect(page.getByText('History repaired')).toBeVisible()
    expect(model.requests[1].messages.slice(-3).map((message) => message.role)).toEqual(['assistant', 'tool', 'user'])
  } finally {
    await model.close()
  }
})
