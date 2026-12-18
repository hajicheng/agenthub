'use client'

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'

const STORAGE_KEY = 'agenthub:composer-height'
export const MIN_COMPOSER_HEIGHT = 44
export const MAX_COMPOSER_HEIGHT = 360

const listeners = new Set<() => void>()

function emitChange() {
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  const onStorage = (event: StorageEvent) => {
    if (event.key === STORAGE_KEY) listener()
  }
  window.addEventListener('storage', onStorage)
  return () => {
    listeners.delete(listener)
    window.removeEventListener('storage', onStorage)
  }
}

function clampHeight(height: number): number {
  return Math.round(Math.min(MAX_COMPOSER_HEIGHT, Math.max(MIN_COMPOSER_HEIGHT, height)))
}

function readStoredHeight(): number | null {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    if (!raw) return null
    const parsed = Number(raw)
    return Number.isFinite(parsed) ? clampHeight(parsed) : null
  } catch {
    return null
  }
}

function writeStoredHeight(height: number | null) {
  try {
    if (height === null) window.localStorage.removeItem(STORAGE_KEY)
    else window.localStorage.setItem(STORAGE_KEY, String(clampHeight(height)))
  } catch {
    // 隐私模式或存储配额满时忽略持久化失败
  }
  emitChange()
}

/** Composer 顶部拖拽调高状态机：拖拽实时更新高度，松手写入 localStorage，双击恢复自动增高 */
export function useComposerResize() {
  const storedHeight = useSyncExternalStore(subscribe, readStoredHeight, () => null)
  const [dragHeight, setDragHeight] = useState<number | null>(null)
  const cleanupRef = useRef<(() => void) | null>(null)

  useEffect(() => () => {
    cleanupRef.current?.()
  }, [])

  const startResize = useCallback((event: React.PointerEvent, currentHeight: number) => {
    event.preventDefault()
    cleanupRef.current?.()

    const startY = event.clientY
    const startHeight = clampHeight(currentHeight)
    let latestHeight = startHeight
    let moved = false

    const onMove = (moveEvent: PointerEvent) => {
      if (!moved && Math.abs(moveEvent.clientY - startY) < 2) return
      moved = true
      latestHeight = clampHeight(startHeight + (startY - moveEvent.clientY))
      setDragHeight(latestHeight)
    }

    const finish = () => {
      cleanup()
      if (moved) writeStoredHeight(latestHeight)
      setDragHeight(null)
    }

    const cleanup = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', finish)
      window.removeEventListener('pointercancel', finish)
      cleanupRef.current = null
    }

    cleanupRef.current = cleanup
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', finish)
    window.addEventListener('pointercancel', finish)
  }, [])

  const resetHeight = useCallback(() => {
    cleanupRef.current?.()
    setDragHeight(null)
    writeStoredHeight(null)
  }, [])

  return {
    height: dragHeight ?? storedHeight,
    resizing: dragHeight !== null,
    startResize,
    resetHeight,
  }
}
