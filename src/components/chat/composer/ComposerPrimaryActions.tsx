'use client'

import { ArrowUp, Loader2, Pause, RotateCcw, Square } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'

const STOP_LANDED_CLICK_GUARD_MS = 500

export interface ComposerPrimaryActionsProps {
  isRunning: boolean
  stopping: boolean
  canRollback: boolean
  planReviewActive: boolean
  canSubmit: boolean
  sending: boolean
  onAbort: (action?: 'abort' | 'pause' | 'rollback') => void
  onSubmit: () => void
}

/** 情境化主操作按钮组：含 500ms 反连点防误触保护，运行态保留暂停/回滚/停止与插话发送 */
export function ComposerPrimaryActions({
  isRunning,
  stopping,
  canRollback,
  planReviewActive,
  canSubmit,
  sending,
  onAbort,
  onSubmit,
}: ComposerPrimaryActionsProps) {
  const [stopGuardActive, setStopGuardActive] = useState(false)
  const stopClickedRef = useRef(false)
  const guardUntilRef = useRef(0)
  const prevRunningRef = useRef(isRunning)
  const guardTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => {
    const justStopped = prevRunningRef.current && !isRunning
    prevRunningRef.current = isRunning
    if (justStopped && stopClickedRef.current) {
      stopClickedRef.current = false
      guardUntilRef.current = Date.now() + STOP_LANDED_CLICK_GUARD_MS
      const activateTimer = setTimeout(() => setStopGuardActive(true), 0)
      if (guardTimerRef.current) clearTimeout(guardTimerRef.current)
      guardTimerRef.current = setTimeout(() => {
        guardUntilRef.current = 0
        setStopGuardActive(false)
      }, STOP_LANDED_CLICK_GUARD_MS)
      return () => clearTimeout(activateTimer)
    }
    if (isRunning) {
      stopClickedRef.current = false
      guardUntilRef.current = 0
      if (guardTimerRef.current) {
        clearTimeout(guardTimerRef.current)
        guardTimerRef.current = null
      }
      const clearTimer = setTimeout(() => setStopGuardActive(false), 0)
      return () => clearTimeout(clearTimer)
    }
  }, [isRunning])

  useEffect(() => () => {
    if (guardTimerRef.current) clearTimeout(guardTimerRef.current)
  }, [])

  const handleStop = (action: 'abort' | 'pause' | 'rollback' = 'abort') => {
    if (action === 'abort') {
      stopClickedRef.current = true
      guardUntilRef.current = Date.now() + STOP_LANDED_CLICK_GUARD_MS
    }
    onAbort(action)
  }

  const handleSubmit = () => {
    if (Date.now() < guardUntilRef.current) return
    onSubmit()
  }

  const sendDisabled = !canSubmit || stopping || stopGuardActive

  return (
    <div className="flex shrink-0 items-center gap-1.5">
      {isRunning && (
        <>
          {stopping && <span role="status" className="text-[11px] text-muted-foreground">正在停止…</span>}
          <Button
            type="button"
            size="icon-xs"
            variant="ghost"
            title="暂停运行"
            aria-label="暂停运行"
            disabled={stopping}
            onClick={() => handleStop('pause')}
            className="size-7 rounded-full text-muted-foreground hover:text-foreground"
          >
            <Pause className="size-3.5" />
          </Button>
          {canRollback && (
            <Button
              type="button"
              size="xs"
              variant="outline"
              disabled={stopping}
              onClick={() => handleStop('rollback')}
              className="h-7 rounded-full px-2.5 text-xs"
            >
              <RotateCcw className="size-3" />
              取消并还原
            </Button>
          )}
          <Button
            type="button"
            onClick={() => handleStop('abort')}
            disabled={stopping}
            size="icon"
            variant="destructive"
            title="中止全部"
            data-testid="composer-abort"
            className="size-8 rounded-full"
          >
            {stopping ? <Loader2 className="size-3.5 animate-spin" /> : <Square className="size-3 fill-current" />}
          </Button>
        </>
      )}

      {planReviewActive ? (
        <Button
          type="button"
          onClick={handleSubmit}
          disabled={sendDisabled}
          size="sm"
          title="提交修改意见 (Enter)"
          data-testid="composer-send"
          className="h-8 rounded-full px-3 text-xs"
        >
          提交修改意见
        </Button>
      ) : (
        <Button
          type="button"
          onClick={handleSubmit}
          disabled={sendDisabled}
          size="icon"
          title="发送 (Enter)"
          data-testid="composer-send"
          className={cn(
            'size-8 rounded-full transition-opacity',
            sendDisabled && 'opacity-40',
          )}
        >
          {sending ? <Loader2 className="size-4 animate-spin" /> : <ArrowUp className="size-4" />}
        </Button>
      )}
    </div>
  )
}
