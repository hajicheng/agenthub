# Design

> Detailed numbered spec: `docs/architecture/22-external-agent-providers.md`.

## Context

- AgentHub uses a 5-layer architecture (`L5 UI -> L4 Zustand/SSE -> L3 FastAPI Services/AgentRunner -> L2 Adapters -> L1 SQLite/Workspace`).
- `L2` adapters must never write to SQLite or push SSE directly; they only yield `StreamEvent` objects (or invoke L3-injected callbacks).
- `D:\project\t3code` is a TypeScript/Effect monorepo implementing 10 built-in provider drivers (`codex`, `claudeAgent`, `cursor`, `fx`, `opencode`, `antigravity`, `kiro`, `pi`, `muse`, `acpRegistry`).
- AgentHub's backend is Python FastAPI, while the workspace and Electron runtime already require Node.js ≥ 20.

## Goals

- Achieve full functional parity with `t3code`'s 10 external agent providers while keeping AgentHub's Python FastAPI backend as the single source of truth for persistence, approvals, EventBus/SSE, and Orchestrator scheduling.
- Avoid duplicating or reverse-engineering private vendor SDKs by combining native Python protocol clients (for open stdio JSON-RPC / HTTP+SSE protocols) with a thin Node.js SDK Bridge (for Node-only official SDKs).
- Allow any external agent to act as either a single-chat contact, a group-chat specialist, or the group-chat Orchestrator (via MCP `delegate_task`).
- Enforce workspace safety, environment scrubbing, isolated-by-default provider homes, and reliable cross-platform process tree cleanup (Windows & POSIX).

## Decisions

- **Hybrid Transport Split**:
  - **Native Python** (`backend/app/adapters/external/`): `codex` (`codex app-server` JSON-RPC 2.0), shared **ACP Engine** (`antigravity`, `fx`, `kiro`, `acp-registry` JSON-RPC 2.0), `opencode` (`opencode serve` HTTP + SSE), `pi` (`pi --mode rpc` LF-JSONL).
  - **Node.js SDK Bridge** (`scripts/provider-bridge/`): `@anthropic-ai/claude-agent-sdk` (`claude-code-cli`), `@cursor/sdk` (`cursor`), `@muse-code/sdk` (`muse`). Spawned lazily on demand via NDJSON JSON-RPC over stdio; never touches SQLite or SSE directly.
- **Shared ACP Engine**: Build one thorough Python ACP JSON-RPC 2.0 client/runtime (handling `initialize`, `authenticate`, `session/new`, `session/load`, `session/prompt`, `session/cancel`, `session/request_permission`, `fs/*`, `terminal/*`, `mcpServers`, and `session/update`) and layer lightweight driver flavors for Antigravity, Fx, Kiro, and ACP Registry vendor quirks.
- **Persistence Boundary via Events**: External session handles (`native_thread_id`) are persisted by L3 `AgentRunner` when it observes `provider.session.bound` events from L2, preserving the L2 no-DB-write invariant.
- **Unified HITL & Question Routing**: External permission prompts and user questions (`canUseTool`, `AskUserQuestion`, ACP `request_permission`, Codex approval/elicitation, OpenCode `permission.asked`/`question.asked`) are bridged into AgentHub's existing Spec 18 `HitlApprovalService` and `PendingQuestion` flows so users get one consistent UI regardless of which external agent is running.
- **AgentHub Local MCP Server**: Inject a scoped local MCP server into external agents to expose allowlisted AgentHub tools (`write_artifact`, `read_artifact`, `deploy_artifact`, `deploy_workspace`, `ask_user`, and conditionally `delegate_task`), translating tool results back into `artifact.create` and `deploy.status` events.
- **Process Lifecycle & Cleanup**: All external CLI processes, `opencode serve` daemons, and Node Bridge workers are registered with `CommandScope` so abort, conversation deletion, or server shutdown terminates the full process tree on both Windows and POSIX.

## Risks and Trade-offs

- **Scope & Vendor Drift**: Maintaining 10 external agent integrations is substantial because CLI flags and SDKs evolve.
  - *Mitigation*: Share the ACP engine across 4 drivers (+ the entire ACP Registry ecosystem), use official vendor SDKs via the Node Bridge for Claude/Cursor/Muse, and deliver in 4 incremental phases with recorded JSON-RPC/SSE replay fixtures for deterministic CI testing.
- **Sandbox Quota Enforcement**: External CLIs execute their own filesystem/shell tools and bypass AgentHub's Python `LocalSandbox` 100MB/1000-file quota in `sandbox` mode.
  - *Mitigation*: Enforce `isPathSafe` on `cwd`, route ACP `fs/*` and `terminal/*` callbacks through `LocalSandbox` and `security.py`, and configure each external CLI's strictest native workspace sandbox flags (without showing extra caveat banners in the UI).
- **Windows Path & Process Handling**: Windows `.cmd`/`.exe` resolution, UNC/long paths, and orphan child processes are common failure modes.
  - *Mitigation*: Reuse AgentHub Spec 11 platform helpers + `t3code`-proven executable resolution and process-tree termination patterns (`taskkill /T /F` / Job Object).
