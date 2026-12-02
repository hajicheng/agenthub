import { rmSync } from 'node:fs'
import path from 'node:path'

const E2E_DATA_DIR = process.env.AGENTHUB_E2E_DATA_DIR ?? path.resolve('.agenthub-data-e2e')

export default function globalTeardown() {
  try {
    rmSync(E2E_DATA_DIR, { recursive: true, force: true })
  } catch {
    // Windows may retain the database handle until Playwright stops its web server.
  }
}
