# Adapters

## Purpose

Defines the AgentPlatformAdapter contract and provider-specific boundaries. Detailed adapter notes live in [05-adapter-interface.md](../../../docs/architecture/05-adapter-interface.md).

## Requirements

### Requirement: Chat adapters SHALL provide current local time

The backend SHALL supply the current host date, time, and UTC offset to chat models for each model request.

#### Scenario: A user asks for the current time

- **WHEN** an agent receives a question about the current time
- **THEN** the model receives a fresh local timestamp as system context.

### Requirement: Adapters SHALL translate provider output to StreamEvent

Each adapter MUST expose `stream(input, signal)` and yield only AgentHub `StreamEvent` objects to the application layer.

#### Scenario: Custom model emits tool calls
- **WHEN** Chat Completions streaming returns function tool call deltas
- **THEN** CustomAgentAdapter accumulates arguments
- **AND** emits AgentHub `tool.call` and `tool.result` events.

### Requirement: CustomAgentAdapter SHALL use Chat Completions compatible providers

CustomAgentAdapter SHALL call OpenAI Chat Completions-compatible endpoints for DeepSeek, OpenAI, and Volcano Ark, with provider-specific base URLs and keys.

#### Scenario: DeepSeek model responds with reasoning
- **WHEN** DeepSeek streams `reasoning_content`
- **THEN** the adapter emits thinking parts
- **AND** includes reasoning content in the assistant message for subsequent turns.

### Requirement: ClaudeCodeAdapter SHALL bridge SDK tool approvals

ClaudeCodeAdapter MUST serialize requests to the Python Anthropic Messages API and use the shared AgentHub runtime for path checks, command blacklist enforcement, durable approval, and tool execution.

#### Scenario: Claude Code proposes a file write in review mode
- **WHEN** the model proposes a workspace write in Ask mode
- **THEN** the runtime persists a pending approval
- **AND** resumes the tool step after the user's decision.

### Requirement: CodexAdapter SHALL use the Codex SDK

CodexAdapter MUST use `@openai/codex-sdk` `runStreamed()` rather than treating CLI spawn as the primary integration path.

#### Scenario: Codex run starts
- **WHEN** a Codex agent receives a prompt
- **THEN** the adapter starts or resumes a Codex thread
- **AND** translates thread, item, tool, and usage events into StreamEvent.

### Requirement: SDK adapters with an MCP bridge SHALL expose allowlisted AgentHub tools

An adapter with an MCP bridge MUST expose only allowlisted AgentHub tools. The Python ClaudeCodeAdapter resolves AgentHub tools through the shared registry.

#### Scenario: Codex creates and deploys an artifact or workspace build
- **WHEN** Codex calls the AgentHub MCP `write_artifact`, `deploy_artifact`, or `deploy_workspace` tool
- **THEN** the adapter translates the MCP result into `artifact.create` or `deploy.status`.

#### Scenario: SDK agent asks a structured user question
- **WHEN** an adapter exposes the AgentHub `ask_user` tool
- **THEN** AgentHub routes it through the shared pending question flow.

### Requirement: Codex Base URL SHALL be Responses compatible

CodexAdapter MUST only accept Codex/Responses-compatible endpoints for `apiBaseUrl`; Chat Completions-only providers such as DeepSeek MUST be rejected or reported with a clear compatibility error.

#### Scenario: User configures DeepSeek for Codex
- **WHEN** `apiBaseUrl` points at `api.deepseek.com`
- **THEN** the adapter rejects the run before reconnect loops
- **AND** the error tells the user to use CustomAgentAdapter.

### Requirement: SDK runtime configuration SHALL be isolated

CodexAdapter MUST set `CODEX_HOME` and `CODEX_SQLITE_HOME` to AgentHub-managed data paths and strip unrelated external `CODEX_*` variables except certificate configuration.

#### Scenario: User has CC Switch configured locally
- **WHEN** AgentHub starts Codex SDK
- **THEN** the child runtime does not read the user's `~/.codex` config
- **AND** AgentHub per-agent settings determine key and base URL.

### Requirement: Claude Code CLI provider inheritance

The Claude Code CLI bridge MUST limit inherited user settings to Anthropic credentials, endpoint and model mappings. It MUST skip inheritance in isolated mode or with explicit connection overrides and MUST NOT persist inherited credentials.

#### Scenario: User switches Claude Code provider with CC Switch
- **WHEN** an inherited provider is probed or starts another run
- **THEN** the bridge uses the current provider settings and avoids reusing a process bound to different settings
- **AND** the model catalog shows distinct configured model IDs when available.

### Requirement: Bounded image delivery

Vision-enabled adapters SHALL accept PNG, JPEG, GIF and WebP up to 5 MiB each and five images per turn, including supported steering inputs. New agents default to vision enabled. Explicit false disables direct delivery.

#### Scenario: A user sends a screenshot
- **WHEN** a user sends a supported screenshot without text
- **THEN** the adapter supplies nonempty prompt text and an image block.
