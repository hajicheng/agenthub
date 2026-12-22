# External Agent Providers

## Purpose

Defines the multi-provider external coding agent runtime (matching `t3code`'s 10 built-in drivers plus dynamic ACP Registry support), including multi-instance configuration, health/model/auth probing, native thread lifecycle, HITL/question bridging, and local MCP tool injection. Detailed design lives in `docs/architecture/22-external-agent-providers.md`.

## ADDED Requirements

### Requirement: AgentHub SHALL support all 10 t3code built-in external provider drivers

The backend SHALL provide drivers for `codex`, `claude-code-cli`, `cursor`, `opencode`, `pi`, `muse`, `antigravity`, `fx`, `kiro`, `deepseek-harness`, and `acp-registry` (supporting both official ACP Registry agents and user-defined custom ACP CLI commands).

#### Scenario: User configures and invokes Codex via app-server
- **WHEN** a Codex provider instance is enabled and an agent bound to it receives a message
- **THEN** the backend spawns or reuses `codex app-server` over JSON-RPC 2.0 stdio
- **AND** streams text, reasoning, tool execution, file changes, and token usage as AgentHub `StreamEvent` objects.

#### Scenario: User installs and invokes an agent from the ACP Registry
- **WHEN** a user searches the ACP Registry and prepares an agent (via exact-version `npx`/`uvx` or SHA-256 verified archive)
- **THEN** the backend verifies package version pinning or archive checksum before extraction
- **AND** runs the agent through the shared ACP JSON-RPC 2.0 runtime.

### Requirement: Provider instances SHALL support multiple isolated profiles per driver

The backend SHALL store multiple `provider_instances` per `driver_kind`, each with independent binary path, launch arguments, custom environment variables, API key, and home directory mode (`isolated` or `inherit_user`).

#### Scenario: Missing CLI binary does not block application startup
- **WHEN** a configured provider's CLI binary is not installed on the host
- **THEN** probing marks that instance `not_installed` with actionable status details
- **AND** other providers and core AgentHub features remain fully operational.

### Requirement: External sessions SHALL persist native thread handles and honor continuation identity

The backend SHALL persist `(conversation_id, agent_id, provider_instance_id) -> native_thread_id` in `provider_sessions` via L3 when L2 emits `provider.session.bound`, and SHALL invalidate reuse when `continuation_key` changes.

#### Scenario: Multi-turn conversation resumes native external thread
- **WHEN** a user sends a second message to an external agent in the same conversation with unchanged `continuation_key`
- **THEN** the runtime resumes the persisted `native_thread_id`
- **AND** falls back to bounded Spec 13 history handoff if the native session is missing or incompatible.

### Requirement: External agent approvals and questions SHALL bridge into AgentHub HITL and ask_user

External provider permission prompts and structured user input requests SHALL route through AgentHub's Spec 18 `HitlApprovalService` (`ask` / `auto` / `full`) and `PendingQuestion` (`ask_user`) flows.

#### Scenario: Claude Code CLI or ACP agent requests permission in Ask mode
- **WHEN** the external agent emits a `canUseTool` or `session/request_permission` request while the conversation is in `ask` mode
- **THEN** AgentHub suspends the request behind a unified HITL approval card
- **AND** forwards the user's approve or reject decision back to the running external process.

### Requirement: External agents SHALL receive allowlisted AgentHub tools via Local MCP Server

The backend SHALL inject a run-scoped `AgentHubLocalMcpServer` exposing allowlisted AgentHub tools (`write_artifact`, `read_artifact`, `deploy_artifact`, `deploy_workspace`, `ask_user`, and `delegate_task` when `can_delegate` is true) to providers that support MCP injection.

#### Scenario: External agent creates a previewable artifact or delegates in group chat
- **WHEN** Codex, Claude Code CLI, Cursor, or an ACP agent invokes `write_artifact` or `delegate_task` over the injected MCP server
- **THEN** L3 executes the tool and L2 emits `artifact.create` or routes the delegation through the Orchestrator graph.

### Requirement: External provider processes SHALL enforce workspace safety and full process-tree cleanup

Every external agent spawn MUST validate `effective_cwd` with `isPathSafe`, scrub unrelated host credential environment variables via `env_policy.py`, route ACP client `fs/*` and `terminal/*` callbacks through `LocalSandbox` and command blacklists, and register all child processes with `CommandScope` for full process-tree termination on Windows and POSIX.

#### Scenario: User aborts an active external agent run
- **WHEN** a user clicks Stop or deletes a conversation while an external CLI or Node SDK Bridge run is active
- **THEN** the runtime sends native cancel/interrupt and terminates the entire child process tree on grace timeout
- **AND** no orphan CLI processes remain running.
