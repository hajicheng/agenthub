'use client'

import type { ReactNode } from 'react'

import { cn } from '@/lib/utils'

export type ComposerBannerTone = 'default' | 'info' | 'warning' | 'danger'

const TONE_CLASS: Record<ComposerBannerTone, string> = {
  default: '',
  info: 'bg-primary/[0.04]',
  warning: 'bg-amber-500/[0.06]',
  danger: 'bg-destructive/[0.06]',
}

/** 吸附在悬浮 Composer 顶部的统一抽屉外壳（宽 calc(100% - 1.5rem)，底边负边距无缝压入主卡背后） */
export function ComposerBannerStackShell({ children, className }: {
  children: ReactNode
  className?: string
}) {
  return (
    <div
      className={cn(
        'banner-stack-mask relative z-0 mx-3 -mb-3.5 max-h-[38vh] overflow-y-auto overflow-x-hidden rounded-t-2xl border border-b-0 border-border-subtle surface-glass pb-3.5 divide-y divide-border/60',
        className,
      )}
    >
      {children}
    </div>
  )
}

export function ComposerBannerItem({
  tone = 'default',
  className,
  children,
}: {
  tone?: ComposerBannerTone
  className?: string
  children: ReactNode
}) {
  return (
    <div className={cn('px-3 py-2 text-xs', TONE_CLASS[tone], className)}>
      {children}
    </div>
  )
}
