import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it, vi } from 'vitest'

import { AgentAvatar } from './agent-avatar'

vi.mock('@/stores/app-store', () => ({
  useAppStore: (select: (state: unknown) => unknown) => select({ providerIcons: { local: 'codex' } }),
}))

function render(agent: Parameters<typeof AgentAvatar>[0]['agent']) {
  return renderToStaticMarkup(createElement(AgentAvatar, { agent }))
}

it.each([
  ['codex', 'codex.svg'], ['claude-code', 'claude.svg'], ['claude-code-cli', 'claude.svg'],
  ['cursor', 'cursor.svg'], ['opencode', 'opencode.svg'],
])('uses the %s logo even after renaming', (adapterName, file) => {
  expect(render({ id: 'a', name: 'Writer', adapterName })).toContain('/icons/skills/' + file)
})

it('uses provider identity before the external agent display name', () => {
  const markup = render({ id: 'a', name: 'Cursor', adapterName: 'external', providerInstanceId: 'local' })
  expect(markup).toContain('codex.svg')
  expect(markup).toContain('dark:invert')
})

it('handles name-only results and keeps custom agents unbranded', () => {
  expect(render({ id: 'a', name: 'Claude Code' })).toContain('claude.svg')
  expect(render({ id: 'b', name: 'Codex', adapterName: 'custom' })).toContain('lucide-bot')
  expect(render({ id: 'ag_orchestrator', name: 'Orchestrator' })).toContain('lucide-network')
})
