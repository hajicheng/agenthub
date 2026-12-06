# Stream Events (Delta)

## ADDED Requirements

### Requirement: StreamEvent SHALL support external provider lifecycle, subagent, and plan events

The `StreamEvent` union SHALL include `provider.status.updated`, `provider.session.bound`, `provider.subagent.updated`, and `provider.plan.updated` without altering existing event contracts.

#### Scenario: External agent reports internal plan and subagent progress
- **WHEN** Codex, Claude Code CLI, ACP, Cursor, or Muse emits plan steps or child subagent status updates
- **THEN** the adapter yields `provider.plan.updated` or `provider.subagent.updated`
- **AND** L3 forwards them over SSE so the frontend updates progress cards in real time.

#### Scenario: External thread binding is persisted by L3
- **WHEN** an external provider creates or resumes a native thread
- **THEN** L2 yields `provider.session.bound`
- **AND** L3 persists the mapping in `provider_sessions` without L2 touching SQLite.
