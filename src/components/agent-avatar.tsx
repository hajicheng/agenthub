'use client'

import { Bot, ClipboardList, CodeXml, Network, Palette, ScanSearch } from 'lucide-react'

import { TargetIcon } from '@/components/skills/TargetIcon'
import { providerIcon } from '@/components/workflow/provider-logo'
import { cn } from '@/lib/utils'
import { useAppStore } from '@/stores/app-store'

interface AgentAvatarProps {
  agent: { id: string; name: string; adapterName?: string; providerInstanceId?: string | null; isOrchestrator?: boolean }
  size?: 'xs' | 'sm' | 'md' | 'lg'
  className?: string
}

const SIZE_CLASS = { xs: 'size-5', sm: 'size-7', md: 'size-8', lg: 'size-9' }
const ROLES: Record<string, React.ReactNode> = {
  ag_orchestrator: <Network />,
  ag_pm: <ClipboardList />,
  ag_designer: <Palette />,
  ag_frontend: <CodeXml />,
  ag_reviewer: <ScanSearch />,
}

function nameIcon(name: string) {
  const key = name.trim().toLowerCase().replace(/[ _]+/g, '-')
  if (key === 'claudecode' || key === 'claude') return 'claude'
  return providerIcon(key) ?? providerIcon('acp-registry', key)
}

export function AgentAvatar({ agent, size = 'md', className }: AgentAvatarProps) {
  const roleId = agent.isOrchestrator ? 'ag_orchestrator' : agent.id
  const instanceIcon = useAppStore((s) =>
    agent.providerInstanceId ? s.providerIcons[agent.providerInstanceId] : undefined,
  )
  const icon = instanceIcon ?? providerIcon(agent.adapterName)
    ?? (!agent.adapterName || agent.adapterName === 'external' ? nameIcon(agent.name) : undefined)

  return (
    <span
      role="img"
      aria-label={agent.name}
      className={cn(
        'inline-flex shrink-0 select-none items-center justify-center rounded-full',
        SIZE_CLASS[size],
        icon ? 'bg-background' : 'bg-muted text-muted-foreground [&>svg]:size-3/5',
        className,
      )}
    >
      {icon ? (
        <TargetIcon icon={icon} className="size-3/4 [&_img]:size-full" />
      ) : (
        Object.hasOwn(ROLES, roleId) ? ROLES[roleId] : <Bot />
      )}
    </span>
  )
}
