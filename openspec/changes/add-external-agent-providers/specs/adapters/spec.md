# Adapters (Delta)

## RENAMED Requirements

- FROM: `### Requirement: CodexAdapter SHALL use the Codex SDK`
- TO: `### Requirement: CodexAdapter SHALL use the Codex app-server protocol`

## MODIFIED Requirements

### Requirement: CodexAdapter SHALL use the Codex app-server protocol

Codex integration MUST invoke the local `codex app-server` JSON-RPC 2.0 stdio runtime via `CodexDriver` rather than raising `NotImplementedError` or depending on `@openai/codex-sdk` in Python.

#### Scenario: Codex run starts
- **WHEN** a Codex agent receives a prompt
- **THEN** the adapter starts or resumes a Codex thread over `codex app-server` JSON-RPC
- **AND** translates thread, item, reasoning, tool, approval, and usage notifications into `StreamEvent`.

### Requirement: SDK runtime configuration SHALL be isolated

External provider drivers MUST default to `homeMode = 'inherit_user'` so locally signed-in CLIs work out of the box (with Codex still isolating `CODEX_HOME` and `CODEX_SQLITE_HOME` under `.agenthub-data/providers/<instanceId>/codex-home/shadow` and copying only `~/.codex/auth.json`), and MUST fully isolate credentials under `.agenthub-data/providers/<instanceId>/` when `homeMode = 'isolated'` or an instance-level `apiKey` is configured.

#### Scenario: User has CC Switch configured locally
- **WHEN** AgentHub starts a Codex instance
- **THEN** the child runtime does not read the user's `~/.codex/config.toml`
- **AND** unrelated host credential environment variables are stripped.

## ADDED Requirements

### Requirement: ExternalProviderAdapter SHALL unify all external CLI and Node SDK Bridge drivers behind AgentPlatformAdapter

`ExternalProviderAdapter` MUST implement `AgentPlatformAdapter.stream(inp, abort_event)`, dispatch by the agent's bound `provider_instance.driver_kind`, and yield only `StreamEvent` objects without writing to SQLite or SSE directly.

#### Scenario: Node-only vendor SDK runs via Bridge
- **WHEN** an agent uses `claude-code-cli`, `cursor`, or `muse`
- **THEN** `ExternalProviderAdapter` communicates with the lazily-spawned `scripts/provider-bridge/` worker over NDJSON JSON-RPC stdio
- **AND** translates bridge notifications and approval callbacks into AgentHub `StreamEvent` and L3 HITL requests.
