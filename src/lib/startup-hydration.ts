export interface InitialHydratorOptions {
  load: () => Promise<void>
  initialDelayMs?: number
  maxDelayMs?: number
  onError?: (error: unknown) => void
}

export interface InitialHydrator {
  trigger: () => void
  dispose: () => void
  isLoaded: () => boolean
}

const DEFAULT_INITIAL_DELAY_MS = 500
const DEFAULT_MAX_DELAY_MS = 5_000

/**
 * 首次数据加载器：后端尚未就绪时（如 Next.js 先于 FastAPI 启动）自动指数退避重试，
 * 也支持在外部事件（如全局 WS `streamConnected` 变 true）到来时立刻取消等待并重试。
 * 一旦成功一次即停止重试，后续 `trigger()` 为空操作。
 */
export function createInitialHydrator(options: InitialHydratorOptions): InitialHydrator {
  const initialDelayMs = options.initialDelayMs ?? DEFAULT_INITIAL_DELAY_MS
  const maxDelayMs = options.maxDelayMs ?? DEFAULT_MAX_DELAY_MS

  let loaded = false
  let inFlight = false
  let disposed = false
  let failureCount = 0
  let retryTimer: ReturnType<typeof setTimeout> | null = null

  const clearTimer = () => {
    if (retryTimer !== null) {
      clearTimeout(retryTimer)
      retryTimer = null
    }
  }

  const scheduleRetry = () => {
    if (disposed || loaded) return
    clearTimer()
    const delay = Math.min(initialDelayMs * 2 ** Math.max(0, failureCount - 1), maxDelayMs)
    retryTimer = setTimeout(() => {
      retryTimer = null
      run()
    }, delay)
  }

  const run = () => {
    if (disposed || loaded || inFlight) return
    clearTimer()
    inFlight = true
    options
      .load()
      .then(() => {
        inFlight = false
        if (disposed) return
        loaded = true
        failureCount = 0
        clearTimer()
      })
      .catch((error: unknown) => {
        inFlight = false
        if (disposed) return
        failureCount += 1
        options.onError?.(error)
        scheduleRetry()
      })
  }

  return {
    trigger: run,
    dispose: () => {
      disposed = true
      clearTimer()
    },
    isLoaded: () => loaded,
  }
}
