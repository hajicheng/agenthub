import type { Viewport } from '@xyflow/react'

export const WORKFLOW_VIEWPORT_CACHE_KEY = 'agenthub:workflow-viewport:v1'
export const WORKFLOW_MIN_ZOOM = 0.2
export const WORKFLOW_MAX_ZOOM = 2.5
export const WORKFLOW_FIT_MAX_ZOOM = 1
export const DEFAULT_WORKFLOW_VIEWPORT: Viewport = { x: 0, y: 0, zoom: 1 }

const MAX_VIEWPORT_CACHE_SIZE = 100

export interface WorkflowViewportStorage {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
}

type ViewportCacheMap = Record<string, Viewport>

function isValidViewport(value: unknown): value is Viewport {
  if (!value || typeof value !== 'object') return false
  const candidate = value as Partial<Viewport>
  return (
    typeof candidate.x === 'number' &&
    typeof candidate.y === 'number' &&
    typeof candidate.zoom === 'number' &&
    Number.isFinite(candidate.x) &&
    Number.isFinite(candidate.y) &&
    Number.isFinite(candidate.zoom) &&
    candidate.zoom >= WORKFLOW_MIN_ZOOM &&
    candidate.zoom <= WORKFLOW_MAX_ZOOM
  )
}

function readCacheMap(storage: WorkflowViewportStorage): ViewportCacheMap {
  try {
    const raw = storage.getItem(WORKFLOW_VIEWPORT_CACHE_KEY)
    if (!raw) return {}
    const parsed: unknown = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    return parsed as ViewportCacheMap
  } catch {
    return {}
  }
}

function writeCacheMap(storage: WorkflowViewportStorage, cache: ViewportCacheMap): void {
  try {
    const entries = Object.entries(cache)
    const normalized = Object.fromEntries(entries.slice(-MAX_VIEWPORT_CACHE_SIZE))
    storage.setItem(WORKFLOW_VIEWPORT_CACHE_KEY, JSON.stringify(normalized))
  } catch {
    // 隐私模式或存储配额满时忽略缓存写入失败
  }
}

/** 按工作流 ID 读取已保存的画布视口，缺失或非法时返回 null */
export function readWorkflowViewportCache(
  storage: WorkflowViewportStorage | null | undefined,
  workflowId: string,
): Viewport | null {
  if (!storage || !workflowId) return null
  const viewport = readCacheMap(storage)[workflowId]
  return isValidViewport(viewport) ? viewport : null
}

/** 按工作流 ID 持久化画布视口（LRU 上限 100 条） */
export function writeWorkflowViewportCache(
  storage: WorkflowViewportStorage | null | undefined,
  workflowId: string,
  viewport: Viewport,
): void {
  if (!storage || !workflowId || !isValidViewport(viewport)) return
  const cache = readCacheMap(storage)
  delete cache[workflowId]
  cache[workflowId] = viewport
  writeCacheMap(storage, cache)
}

/** 移除指定工作流的视口缓存 */
export function deleteWorkflowViewportCache(
  storage: WorkflowViewportStorage | null | undefined,
  workflowId: string,
): void {
  if (!storage || !workflowId) return
  const cache = readCacheMap(storage)
  if (!(workflowId in cache)) return
  delete cache[workflowId]
  writeCacheMap(storage, cache)
}
