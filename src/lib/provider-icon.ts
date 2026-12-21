const icons: Record<string, string> = {
  workbuddy: 'workbuddy',
  codex: 'codex', 'claude-code': 'claude', 'claude-code-cli': 'claude', 'deepseek-harness': 'deepseek-harness',
  opencode: 'opencode', cursor: 'cursor', pi: 'pi', antigravity: 'antigravity', kiro: 'kiro',
}
const registryIcons = ['copilot', 'gemini', 'windsurf', 'hermes', 'workbuddy']

export function providerIcon(driverKind?: string, acpAgentId?: string | null) {
  if (driverKind === 'acp-registry') {
    const parts = acpAgentId?.toLowerCase().split(/[-_/]/)
    return registryIcons.find((name) => parts?.includes(name))
  }
  return driverKind && Object.hasOwn(icons, driverKind) ? icons[driverKind] : undefined
}

export function supportsProviderLogo(driverKind?: string): boolean {
  return !!driverKind && (Object.hasOwn(icons, driverKind) || ['acp-registry', 'muse', 'fx'].includes(driverKind))
}
