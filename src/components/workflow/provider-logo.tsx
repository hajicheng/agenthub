import { Terminal } from 'lucide-react'

import { TargetIcon } from '@/components/skills/TargetIcon'
import { providerIcon } from '@/lib/provider-icon'

export { providerIcon, supportsProviderLogo } from '@/lib/provider-icon'

export function ProviderLogo({ driverKind, acpAgentId, icon: explicitIcon, accentColor, size = 18, forceDark = true }: {
  driverKind?: string
  acpAgentId?: string | null
  icon?: string
  accentColor?: string | null
  size?: number
  forceDark?: boolean
}) {
  const icon = explicitIcon ?? providerIcon(driverKind, acpAgentId)
  return <span aria-hidden="true" className="inline-flex shrink-0 items-center justify-center" style={{ width: size, height: size }}>
    {icon ? <TargetIcon icon={icon} forceDark={forceDark} className="!size-full [&_img]:size-full" />
      : <span className="flex size-full items-center justify-center rounded bg-white/10 text-white/75"
          style={{ color: accentColor && /^#[\da-f]{3,8}$/i.test(accentColor) ? accentColor : undefined }}>
          <Terminal size={Math.round(size * 0.72)} />
        </span>}
  </span>
}
