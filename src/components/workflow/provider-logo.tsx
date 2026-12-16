import { Terminal } from 'lucide-react'

import { TargetIcon } from '@/components/skills/TargetIcon'

const icons: Record<string, string> = {
  codex: 'codex', 'claude-code-cli': 'claude', 'deepseek-harness': 'deepseek-harness',
  opencode: 'opencode', cursor: 'cursor', pi: 'pi', antigravity: 'antigravity', kiro: 'kiro',
}
const registryIcons = ['copilot', 'gemini', 'windsurf', 'hermes']

export function supportsProviderLogo(driverKind?: string): boolean {
  return !!driverKind && (Object.hasOwn(icons, driverKind) || ['acp-registry', 'muse', 'fx'].includes(driverKind))
}

export function ProviderLogo({ driverKind, acpAgentId, accentColor, size = 18, forceDark = true }: {
  driverKind?: string
  acpAgentId?: string | null
  accentColor?: string | null
  size?: number
  forceDark?: boolean
}) {
  const icon = driverKind === 'acp-registry'
    ? registryIcons.find((name) => acpAgentId?.split(/[-_/]/).includes(name))
    : driverKind && Object.hasOwn(icons, driverKind) ? icons[driverKind] : undefined
  return <span aria-hidden="true" className="inline-flex shrink-0 items-center justify-center" style={{ width: size, height: size }}>
    {icon ? <TargetIcon icon={icon} forceDark={forceDark} className="!size-full [&_img]:size-full" />
      : <span className="flex size-full items-center justify-center rounded bg-white/10 text-white/75"
          style={{ color: accentColor && /^#[\da-f]{3,8}$/i.test(accentColor) ? accentColor : undefined }}>
          <Terminal size={Math.round(size * 0.72)} />
        </span>}
  </span>
}
