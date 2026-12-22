# Proposal

> Detailed numbered spec: `docs/architecture/22-external-agent-providers.md`.

## Why

AgentHub's FastAPI backend currently only runs LLM API-level tool loops (`CustomAgentAdapter` for OpenAI-compatible Chat Completions and `ClaudeCodeAdapter` for Python Anthropic Messages API), while `CodexAdapter` is a stub that raises `NotImplementedError`. Users cannot invoke real external coding agents installed locally or via managed registries (such as Codex, Claude Code CLI, Cursor, OpenCode, Pi, Muse, Antigravity, Fx, Kiro, or ACP Registry agents like Gemini CLI, GitHub Copilot, Devin, Kimi, Factory Droid, and Mistral Vibe).

Referencing `D:\project\t3code`, which supports all 10 built-in provider drivers (plus dynamic ACP Registry discovery and installation), AgentHub should support the full t3code external agent ecosystem while preserving AgentHub's 5-layer architecture, IM group chat & Orchestrator delegation, unified Spec 18 HITL approvals, `ask_user` flow, Artifact preview/deploy, and Workspace safety boundaries.

## What Changes

- Add an **External Agent Provider Runtime** supporting 100% of `t3code`'s 10 built-in drivers:
  1. `codex` (`codex app-server` JSON-RPC 2.0 over stdio)
  2. `claude-code-cli` (`@anthropic-ai/claude-agent-sdk` / local `claude` CLI)
  3. `cursor` (`@cursor/sdk`)
  4. `opencode` (`opencode serve` HTTP REST + SSE, v2/v1)
  5. `pi` (`pi --mode rpc` LF-delimited JSONL over stdio)
  6. `muse` (`@muse-code/sdk` MSP JSON-RPC over stdio)
  7. `antigravity` (ACP JSON-RPC 2.0 over stdio + Antigravity flavor)
  8. `fx` (ACP JSON-RPC 2.0 over stdio + Fx flavor)
  9. `kiro` (ACP JSON-RPC 2.0 over stdio + Kiro flavor)
  10. `acp-registry` (official ACP Registry search/install/uninstall + custom ACP CLI + t3code vendor flavors)
- Add **multi-instance provider management** (`provider_instances`), cached health/model/skills/auth/usage probes, and **persistent native session bindings** (`provider_sessions`) for thread resume, steer, interrupt, compact, rollback, fork, and cross-provider handoff.
- Add a **hybrid transport layer**: native Python protocol clients for open wire protocols (Codex app-server, ACP, OpenCode HTTP+SSE, Pi RPC) plus a thin, stateless **Node.js SDK Bridge** (`scripts/provider-bridge/`) for Node-only official SDKs (`@anthropic-ai/claude-agent-sdk`, `@cursor/sdk`, `@muse-code/sdk`).
- Add **`AgentHubLocalMcpServer`** injected into external agents so they can invoke allowlisted AgentHub tools (`write_artifact`, `read_artifact`, `deploy_artifact`, `deploy_workspace`, `ask_user`, and `delegate_task` when acting as Orchestrator).
- Bridge external agent permission requests and user questions into AgentHub's Spec 18 HITL approval gateway and `ask_user` dialog, and normalize subagent/plan progress into `StreamEvent`.

## Capabilities

### New Capabilities

- `external-agent-providers` — covers multi-instance provider management, health/auth/model/skills/usage probing, native Python + Node SDK Bridge transports for all 10 t3code drivers, ACP Registry managed installation, native thread lifecycle (resume/steer/interrupt/compact/rollback/fork), and `AgentHubLocalMcpServer`.

### Modified Capabilities

- `adapters` — replace `CodexAdapter` stub with real Codex `app-server` driver, add unified `ExternalProviderAdapter` facade for all 10 external drivers, and document Node SDK Bridge & MCP injection boundaries.
- `persistence` — add `provider_instances` and `provider_sessions` tables, plus `agents.provider_instance_id` and `agents.provider_options_json`.
- `stream-events` — add `provider.status.updated`, `provider.session.bound`, `provider.subagent.updated`, and `provider.plan.updated`.

## Impact

Affects FastAPI L1/L2/L3 (`backend/app/db/`, `backend/app/adapters/external/`, `backend/app/services/`, `backend/app/routers/`), adds a lightweight Node.js SDK bridge (`scripts/provider-bridge/`), and extends shared `StreamEvent` / entity types (`src/shared/types.ts`). Frontend UI design is intentionally deferred and will be specified separately. All `CLAUDE.md §6.2` architecture and dependency decisions have been confirmed in `docs/architecture/22-external-agent-providers.md §11`.
