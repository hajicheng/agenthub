import { BrowserWindow, screen, type Rectangle } from 'electron'
import fs from 'node:fs'
import path from 'node:path'

export const MIN_WINDOW_WIDTH = 980
export const MIN_WINDOW_HEIGHT = 600
const DEFAULT_WINDOW_WIDTH = 1480
const DEFAULT_WINDOW_HEIGHT = 920
const MAX_DEFAULT_WIDTH_RATIO = 0.86
const MAX_DEFAULT_HEIGHT_RATIO = 0.88
const WINDOW_STATE_VERSION = 2
const PERSIST_DEBOUNCE_MS = 400
const MIN_VISIBLE_OVERLAP_W = 240
const MIN_VISIBLE_OVERLAP_H = 120

export interface InitialWindowState {
  bounds: { x?: number; y?: number; width: number; height: number }
  maximized: boolean
}

interface PersistedWindowState {
  version: number
  x: number
  y: number
  width: number
  height: number
  maximized: boolean
}

function isFiniteInt(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

function hasVisibleAreaOnAnyDisplay(bounds: Rectangle, displays: readonly Rectangle[]): boolean {
  if (displays.length === 0) return false
  return displays.some((area) => {
    const overlapW = Math.min(bounds.x + bounds.width, area.x + area.width) - Math.max(bounds.x, area.x)
    const overlapH = Math.min(bounds.y + bounds.height, area.y + area.height) - Math.max(bounds.y, area.y)
    return overlapW >= MIN_VISIBLE_OVERLAP_W && overlapH >= MIN_VISIBLE_OVERLAP_H
  })
}

function getDefaultBounds(): InitialWindowState['bounds'] {
  try {
    const area = screen.getPrimaryDisplay().workArea
    const maxW = Math.max(MIN_WINDOW_WIDTH, Math.round(area.width * MAX_DEFAULT_WIDTH_RATIO))
    const maxH = Math.max(MIN_WINDOW_HEIGHT, Math.round(area.height * MAX_DEFAULT_HEIGHT_RATIO))
    const width = Math.min(DEFAULT_WINDOW_WIDTH, maxW)
    const height = Math.min(DEFAULT_WINDOW_HEIGHT, maxH)
    return {
      x: Math.round(area.x + (area.width - width) / 2),
      y: Math.round(area.y + (area.height - height) / 2),
      width,
      height,
    }
  } catch {
    // Fall back to fixed dimensions if display metrics are unavailable.
  }
  return { width: DEFAULT_WINDOW_WIDTH, height: DEFAULT_WINDOW_HEIGHT }
}

/** 首次启动以居中大窗口打开（最高 1480×920 且不超过屏幕 86%/88%），后续启动恢复上次窗口位置、大小与最大化态 */
export function resolveInitialWindowState(stateFile: string): InitialWindowState {
  const defaultBounds = getDefaultBounds()
  let raw: unknown
  try {
    if (!fs.existsSync(stateFile)) {
      return { bounds: defaultBounds, maximized: false }
    }
    raw = JSON.parse(fs.readFileSync(stateFile, 'utf8'))
  } catch {
    return { bounds: defaultBounds, maximized: false }
  }

  if (!raw || typeof raw !== 'object') {
    return { bounds: defaultBounds, maximized: false }
  }
  const candidate = raw as Partial<PersistedWindowState>
  if (
    candidate.version !== WINDOW_STATE_VERSION ||
    !isFiniteInt(candidate.x) ||
    !isFiniteInt(candidate.y) ||
    !isFiniteInt(candidate.width) ||
    !isFiniteInt(candidate.height) ||
    candidate.width < MIN_WINDOW_WIDTH ||
    candidate.height < MIN_WINDOW_HEIGHT
  ) {
    return { bounds: defaultBounds, maximized: false }
  }

  const savedBounds: Rectangle = {
    x: Math.round(candidate.x),
    y: Math.round(candidate.y),
    width: Math.round(candidate.width),
    height: Math.round(candidate.height),
  }

  let workAreas: Rectangle[] = []
  try {
    workAreas = screen.getAllDisplays().map((d) => d.workArea)
  } catch {
    return { bounds: defaultBounds, maximized: false }
  }

  if (!hasVisibleAreaOnAnyDisplay(savedBounds, workAreas)) {
    return { bounds: defaultBounds, maximized: false }
  }

  return {
    bounds: savedBounds,
    maximized: candidate.maximized === true,
  }
}

/** 监听窗口移动、缩放与最大化事件，防抖写入 window-state.json 并在关闭时立即落盘 */
export function trackWindowState(win: BrowserWindow, stateFile: string): void {
  let timer: ReturnType<typeof setTimeout> | null = null

  const writeNow = () => {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
    if (win.isDestroyed() || win.isMinimized()) return
    const normal = win.getNormalBounds()
    if (normal.width < MIN_WINDOW_WIDTH || normal.height < MIN_WINDOW_HEIGHT) return
    const payload: PersistedWindowState = {
      version: WINDOW_STATE_VERSION,
      x: Math.round(normal.x),
      y: Math.round(normal.y),
      width: Math.round(normal.width),
      height: Math.round(normal.height),
      maximized: win.isMaximized(),
    }
    try {
      fs.mkdirSync(path.dirname(stateFile), { recursive: true })
      const tmpFile = `${stateFile}.tmp`
      fs.writeFileSync(tmpFile, JSON.stringify(payload, null, 2), 'utf8')
      fs.renameSync(tmpFile, stateFile)
    } catch {
      // Ignore transient filesystem errors during window resize/quit.
    }
  }

  const scheduleWrite = () => {
    if (timer !== null) clearTimeout(timer)
    timer = setTimeout(writeNow, PERSIST_DEBOUNCE_MS)
  }

  win.on('resize', scheduleWrite)
  win.on('move', scheduleWrite)
  win.on('maximize', scheduleWrite)
  win.on('unmaximize', scheduleWrite)
  win.on('close', writeNow)
}
