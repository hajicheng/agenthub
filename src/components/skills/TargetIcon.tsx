'use client'

import { Bot, Cpu, Sparkles, Terminal } from 'lucide-react'

import { cn } from '@/lib/utils'

const ICON_ASSETS: Record<string, { src: string; invertInDark?: boolean }> = {
  claude: { src: '/icons/skills/claude.svg' },
  codex: { src: '/icons/skills/codex.svg', invertInDark: true },
  hermes: { src: '/icons/skills/hermes.png' },
  'deepseek-harness': { src: '/icons/skills/deepseek-harness.svg' },
  workbuddy: { src: '/icons/skills/workbuddy.svg' },
  antigravity: { src: '/icons/skills/antigravity.svg' },
  gemini: { src: '/icons/skills/gemini.svg' },
  cursor: { src: '/icons/skills/cursor.svg', invertInDark: true },
  opencode: { src: '/icons/skills/opencode.svg' },
  kiro: { src: '/icons/skills/kiro.svg', invertInDark: true },
  pi: { src: '/icons/skills/pi.svg' },
  windsurf: { src: '/icons/skills/windsurf.svg', invertInDark: true },
  copilot: { src: '/icons/skills/copilot.svg', invertInDark: true },
}

export function TargetIcon({
  icon,
  avatar,
  detected = true,
  forceDark = false,
  className,
}: {
  icon: string
  avatar?: string | null
  detected?: boolean
  forceDark?: boolean
  className?: string
}) {
  if (avatar) {
    return (
      <span
        className={cn(
          'inline-flex size-5 items-center justify-center rounded bg-muted/80 text-xs leading-none select-none',
          !detected && 'opacity-45',
          className,
        )}
      >
        {avatar}
      </span>
    )
  }

  if (icon === 'agenthub') {
    return (
      <span
        className={cn(
          'inline-flex size-5 items-center justify-center rounded bg-primary/15 text-primary',
          !detected && 'opacity-45',
          className,
        )}
      >
        <Sparkles className="size-3.5" />
      </span>
    )
  }

  const asset = ICON_ASSETS[icon]
  if (asset) {
    return (
      <span
        className={cn(
          'inline-flex size-5 items-center justify-center select-none',
          !detected && 'opacity-45',
          className,
        )}
      >
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          src={asset.src}
          alt=""
          width={20}
          height={20}
          draggable={false}
          className={cn(
            'size-5 object-contain',
            asset.invertInDark && (forceDark ? 'invert' : 'dark:invert'),
          )}
        />
      </span>
    )
  }

  return (
    <span
      className={cn(
        'inline-flex size-5 items-center justify-center rounded bg-muted text-muted-foreground',
        !detected && 'opacity-45',
        className,
      )}
    >
      {icon === 'provider' ? (
        <Cpu className="size-3.5" />
      ) : icon === 'bot' ? (
        <Bot className="size-3.5" />
      ) : (
        <Terminal className="size-3.5" />
      )}
    </span>
  )
}
