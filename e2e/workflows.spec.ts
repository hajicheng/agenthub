import { expect, test } from '@playwright/test'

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
  await expect(page.locator('[data-node-status="completed"]')).toHaveCount(3)
  await canvas.getByText('Mock 节点', { exact: true }).click()
  await expect(page.getByLabel('节点实时日志')).toContainText('Mock Agent')
})
