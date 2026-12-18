import { useEffect, useState } from 'react'

/** active 期间每秒累计；支持传入后端已上报的 baseElapsedMs，刷新后仍保持连贯 */
export function useElapsedSeconds(active: boolean, baseElapsedMs = 0): number {
  const baseSeconds = Math.max(0, Math.floor(baseElapsedMs / 1000))
  const [seconds, setSeconds] = useState(baseSeconds)
  useEffect(() => {
    if (!active) return
    const started = Date.now()
    const timer = setInterval(() => {
      setSeconds((prev) => Math.max(prev, Math.floor((baseElapsedMs + Date.now() - started) / 1000)))
    }, 1000)
    return () => clearInterval(timer)
  }, [active, baseElapsedMs])
  return Math.max(seconds, baseSeconds)
}
