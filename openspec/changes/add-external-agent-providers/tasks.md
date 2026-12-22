# Tasks

> Detailed design and confirmed decisions live in `docs/architecture/22-external-agent-providers.md`. Ready for phased implementation.

## Phase 1: Core Infrastructure, MCP Bridge, Codex & Claude Code CLI (P0)

- [x] 1.1 Add SQLite schema migrations (`provider_instances`, `provider_sessions`, `agents.provider_instance_id`, `agents.provider_options_json`) in `backend/app/db/bootstrap.py` and corresponding row mappers/models.
- [x] 1.2 Implement L3 `ProviderInstanceManager` (CRUD, probe caching, isolated vs inherited home directory layout under `.agenthub-data/providers/<id>/`, env scrubbing via `env_policy.py`) and REST endpoints under `/api/providers/*`.
- [x] 1.3 Implement L3 `ExternalSessionManager` (session pooling, idle eviction, `CommandScope` process-tree cleanup on Windows/POSIX, `provider.session.bound` persistence, cross-provider history handoff).
- [x] 1.4 Implement `AgentHubLocalMcpServer` (scoped run token, allowlisted `write_artifact`, `read_artifact`, `deploy_artifact`, `deploy_workspace`, `ask_user`, and conditional `delegate_task`) with stdio and loopback HTTP/SSE transports.
- [x] 1.5 Implement L2 `ExternalProviderAdapter` facade + `StreamEvent` extensions (`provider.status.updated`, `provider.session.bound`, `provider.subagent.updated`, `provider.plan.updated`) and register in `AdapterRegistry`.
- [x] 1.6 Implement native Python `CodexAppServerClient` & `CodexDriver` (`codex app-server` JSON-RPC 2.0 stdio, isolated/shadow `CODEX_HOME`, thread start/resume/fork/rollback/compact/steer/interrupt, approval & elicitation bridge, model/skills/usage probe, Responses Base URL validation).
- [x] 1.7 Implement Node.js SDK Bridge (`scripts/provider-bridge/`) NDJSON JSON-RPC worker + `ClaudeCodeCliDriver` (`@anthropic-ai/claude-agent-sdk`, `canUseTool` HITL bridge, `AskUserQuestion` -> `ask_user`, MCP injection, session resume/fork/compact, subagent projection, usage limits).
- [x] 1.8 Add unit tests with recorded JSON-RPC replay fixtures for `CodexDriver`, `ClaudeCodeCliDriver`, and `AgentHubLocalMcpServer`.

## Phase 2: Shared ACP Engine, Antigravity, Fx, Kiro & ACP Registry (P1)

- [x] 2.1 Implement native Python `AcpClient` and `AcpSessionRuntime` (JSON-RPC 2.0 over stdio: `initialize`, `authenticate`, `session/new`, `session/load`, `session/prompt`, `session/cancel`, `session/set_mode`, `session/set_config_option`, `session/request_permission` -> HITL, `fs/*` -> `LocalSandbox`, `terminal/*` -> `CommandScope` + blacklist, MCP over ACP).
- [x] 2.2 Implement `AntigravityDriver` flavor (profile management, OAuth/key auth flow, managed CLI version check, thinking/mode config, skills discovery, child work projection, usage limits).
- [x] 2.3 Implement `FxDriver` flavor (`fx.steer`, effort/model config options, subagent `run`/`message` projection).
- [x] 2.4 Implement `KiroDriver` flavor (`_session/steer`, `_kiro/session/compact`, `_meta.kiro.messageId` turn fork, autopilot/agent/effort/model config options, subagent projection).
- [x] 2.5 Implement `AcpRegistryDriver` & `AcpRegistryManager` (official registry fetch/cache, search API, managed `npx@exact` / `uvx@exact` / SHA-256 verified archive installer & uninstaller, custom ACP CLI command support, vendor compatibility flavors: `claude-acp`, `copilot-acp`, `devin-acp`, `droid-acp`, `kimi-acp`, `omp-acp`, `opencode-acp`, `mistral-vibe`).
- [x] 2.6 Add ACP protocol & flavor unit tests (including archive SHA-256 & path-traversal security tests).

## Phase 3: OpenCode, Pi, Cursor & Muse Drivers (P2)

- [x] 3.1 Implement native Python `OpenCodeDriver` (`opencode serve` process/port ledger, HTTP REST + SSE v2/v1 client, `permission.asked` -> HITL, `question.asked` -> `ask_user`, session resume/fork/compact/abort, MCP injection, usage limits).
- [x] 3.2 Implement native Python `PiDriver` (`pi --mode rpc` strict LF-JSONL client, `get_available_models`, `prompt`/`steer`/`abort`/`compact`, temporary MCP extension injection, `PI_SUBAGENT_ASYNC_JSON:` projection, usage reader).
- [x] 3.3 Implement `CursorDriver` via Node.js SDK Bridge (`@cursor/sdk`, model selection, workspace MCP injection, skills discovery, approval/elicitation, thread rollback, subagent projection, rate-limit classification).
- [x] 3.4 Implement `MuseDriver` via Node.js SDK Bridge (`@muse-code/sdk` MSP connection, approval/permission profiles, reasoning effort, todo/plan updates, subagent projection, usage limits).
- [x] 3.5 Add replay/mock unit tests for OpenCode, Pi, Cursor, and Muse drivers.

## Phase 4: Shared Types & Verification (P3)

- [x] 4.1 Update `src/shared/types.ts` with external provider entities (`ProviderInstance`, `ProviderSnapshot`, `ProviderCapabilities`) and new `StreamEvent` variants.
- [x] 4.2 Run `pnpm typecheck`, `pnpm lint`, and backend `pytest` verification.

> Note: Frontend UI tasks are intentionally omitted here and will be added once the user defines the desired frontend UX.
