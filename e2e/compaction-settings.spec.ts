import { expect, test } from '@playwright/test'

test('选择独立压缩模型，保存后重新打开仍保留设置', async ({ page, request }) => {
  const url = '/api/settings'
  const original = (await (await request.get(url)).json()).settings.guardrailsConfig
  try {
    await page.goto('/')
    const openSettings = async () => {
      await page.getByRole('button', { name: 'API 设置' }).click()
      await page.getByRole('tab', { name: '上下文压缩' }).click()
    }
    await openSettings()
    await page.getByRole('button', { name: '压缩方式' }).click()
    await page.getByRole('menuitemradio', { name: 'DeepSeek' }).click()
    const model = page.getByLabel('压缩模型', { exact: true })
    await expect(model).toHaveValue('deepseek-chat')
    await page.getByRole('button', { name: '选择已有模型' }).click()
    await page.getByRole('menuitemradio', { name: 'deepseek-v4-flash' }).click()
    await expect(model).toHaveValue('deepseek-v4-flash')
    await model.fill('summary-test')
    const threshold = page.getByRole('spinbutton', { name: /触发阈值/ })
    await threshold.fill('55')
    await page.getByRole('spinbutton', { name: /摘要上限/ }).fill('1500')
    await page.getByRole('checkbox', { name: /模型压缩失败/ }).click()
    await page.getByRole('button', { name: '保存', exact: true }).click()
    await expect(page.getByRole('dialog')).toBeHidden()
    await page.reload()
    await openSettings()
    await expect(model).toHaveValue('summary-test')
    await expect(threshold).toHaveValue('55')
    await expect(page.getByRole('spinbutton', { name: /摘要上限/ })).toHaveValue('1500')
    await expect(page.getByRole('checkbox', { name: /模型压缩失败/ })).not.toBeChecked()
    await page.getByRole('button', { name: '恢复压缩默认设置' }).click()
    await expect(threshold).toHaveValue('75')
  } finally {
    await request.patch(url, { data: { guardrailsConfig: original } })
  }
})
