import { describe, expect, it } from 'vitest'

import {
  deleteWorkflowViewportCache,
  readWorkflowViewportCache,
  WORKFLOW_VIEWPORT_CACHE_KEY,
  writeWorkflowViewportCache,
  type WorkflowViewportStorage,
} from './workflow-viewport-cache'

function createMemoryStorage(): WorkflowViewportStorage {
  const map = new Map<string, string>()
  return {
    getItem: (key) => map.get(key) ?? null,
    setItem: (key, value) => {
      map.set(key, value)
    },
  }
}

describe('workflow-viewport-cache', () => {
  it('reads and writes valid viewports per workflow id', () => {
    const storage = createMemoryStorage()
    expect(readWorkflowViewportCache(storage, 'wf-1')).toBeNull()

    writeWorkflowViewportCache(storage, 'wf-1', { x: 120, y: -40, zoom: 0.85 })
    writeWorkflowViewportCache(storage, 'wf-2', { x: 0, y: 0, zoom: 1 })

    expect(readWorkflowViewportCache(storage, 'wf-1')).toEqual({ x: 120, y: -40, zoom: 0.85 })
    expect(readWorkflowViewportCache(storage, 'wf-2')).toEqual({ x: 0, y: 0, zoom: 1 })
  })

  it('ignores invalid or out-of-range zoom values', () => {
    const storage = createMemoryStorage()
    writeWorkflowViewportCache(storage, 'wf-bad-high', { x: 0, y: 0, zoom: 5 })
    writeWorkflowViewportCache(storage, 'wf-bad-low', { x: 0, y: 0, zoom: 0.05 })
    writeWorkflowViewportCache(storage, 'wf-bad-nan', { x: Number.NaN, y: 0, zoom: 1 })

    expect(readWorkflowViewportCache(storage, 'wf-bad-high')).toBeNull()
    expect(readWorkflowViewportCache(storage, 'wf-bad-low')).toBeNull()
    expect(readWorkflowViewportCache(storage, 'wf-bad-nan')).toBeNull()
  })

  it('evicts oldest entries beyond 100 workflows and deletes entries cleanly', () => {
    const storage = createMemoryStorage()
    for (let i = 0; i < 105; i++) {
      writeWorkflowViewportCache(storage, `wf-${i}`, { x: i, y: i, zoom: 1 })
    }
    const raw = JSON.parse(storage.getItem(WORKFLOW_VIEWPORT_CACHE_KEY) ?? '{}') as Record<string, unknown>
    expect(Object.keys(raw)).toHaveLength(100)
    expect(readWorkflowViewportCache(storage, 'wf-0')).toBeNull()
    expect(readWorkflowViewportCache(storage, 'wf-104')).toEqual({ x: 104, y: 104, zoom: 1 })

    deleteWorkflowViewportCache(storage, 'wf-104')
    expect(readWorkflowViewportCache(storage, 'wf-104')).toBeNull()
  })
})
