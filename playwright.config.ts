import { randomUUID } from 'node:crypto'
import { tmpdir } from 'node:os'
import path from 'node:path'

import { defineConfig, devices } from '@playwright/test'

/** E2E 专用隔离数据目录（AGENTHUB_DATA_DIR），与 global-setup 共用同一路径。 */
export const E2E_DATA_DIR = process.env.AGENTHUB_E2E_DATA_DIR ?? path.join(tmpdir(), 'agenthub-e2e', randomUUID())
process.env.AGENTHUB_E2E_DATA_DIR = E2E_DATA_DIR
const backendPort = Number(process.env.AGENTHUB_E2E_BACKEND_PORT ?? 8000)
const frontendPort = Number(process.env.AGENTHUB_E2E_FRONTEND_PORT ?? 3000)
const backendUrl = `http://127.0.0.1:${backendPort}`
const baseURL = `http://localhost:${frontendPort}`
const serverEnv = {
  ...process.env,
  AGENTHUB_BACKEND_URL: backendUrl,
  AGENTHUB_DATA_DIR: E2E_DATA_DIR,
  AGENTHUB_WORKSPACES_DIR: path.join(E2E_DATA_DIR, 'workspaces'),
  LANGFUSE_TRACING_ENABLED: 'false',
  NO_PROXY: [process.env.NO_PROXY, 'localhost', '127.0.0.1', '::1'].filter(Boolean).join(','),
}

export default defineConfig({
  testDir: 'e2e',
  fullyParallel: false,
  workers: 1, // SQLite 单文件 + 全局事件流，串行避免相互干扰
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: 'list',
  timeout: 60_000,
  expect: { timeout: 15_000 },
  globalSetup: './e2e/global-setup.ts',
  globalTeardown: './e2e/global-teardown.ts',
  use: {
    baseURL,
    trace: 'on-first-retry',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'],
    launchOptions: { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH },
  } }],
  webServer: [{
    command: `uv --directory backend run python -m uvicorn app.main:app --host 127.0.0.1 --port ${backendPort}`,
    url: `${backendUrl}/health`,
    reuseExistingServer: false,
    timeout: 120_000,
    env: serverEnv,
  }, {
    command: `pnpm frontend:dev --port ${frontendPort}`,
    url: `${baseURL}/api/platform`,
    reuseExistingServer: false,
    timeout: 120_000,
    env: serverEnv,
  }],
})
