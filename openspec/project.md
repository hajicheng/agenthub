# AgentHub OpenSpec Project

## Purpose

AgentHub is a local multi-agent collaboration app that turns agent work into an IM-style workspace. Users create single-agent or group conversations, route messages to Claude Code, Codex, or custom OpenAI-compatible agents, preview generated artifacts, and approve file changes inside local workspaces.

## Contract and design index

[Capability specs](specs/) are the only authoritative requirements. Proposed changes and their acceptance scenarios live in [changes/](changes/) until merged. Keep implementation notes, examples and historical designs in [docs/architecture](../docs/architecture/). Existing numbers identify references, not separate contracts.

| Design reference | Primary capability or status |
|---|---|
| [01-core-entities](../docs/architecture/01-core-entities.md) | [core-domain](specs/core-domain/spec.md) |
| [02-stream-events](../docs/architecture/02-stream-events.md) | [stream-events](specs/stream-events/spec.md) |
| [03-message-parts](../docs/architecture/03-message-parts.md) | [message-parts](specs/message-parts/spec.md) |
| [04-artifacts](../docs/architecture/04-artifacts.md) | [artifacts](specs/artifacts/spec.md) |
| [05-adapter-interface](../docs/architecture/05-adapter-interface.md) | [adapters](specs/adapters/spec.md) |
| [06-orchestrator-flow](../docs/architecture/06-orchestrator-flow.md) | [orchestrator](specs/orchestrator/spec.md) |
| [07-tools](../docs/architecture/07-tools.md) | [tools](specs/tools/spec.md) |
| [08-db-schema](../docs/architecture/08-db-schema.md) | [persistence](specs/persistence/spec.md) |
| [09-frontend-architecture](../docs/architecture/09-frontend-architecture.md) | [frontend](specs/frontend/spec.md) |
| [10-agent-builder](../docs/architecture/10-agent-builder.md) | [agent-builder](specs/agent-builder/spec.md) |
| [11-platform](../docs/architecture/11-platform.md) | [platform-security](specs/platform-security/spec.md) |
| [12-desktop-electron](../docs/architecture/12-desktop-electron.md) | [desktop-electron](specs/desktop-electron/spec.md) |
| [13-conversation-context](../docs/architecture/13-conversation-context.md) | [conversation-context](specs/conversation-context/spec.md) |
| [14-mobile-remote](../docs/architecture/14-mobile-remote.md) | [mobile-companion](specs/mobile-companion/spec.md) |
| [15-external-mcp](../docs/architecture/15-external-mcp.md) | Proposal only |
| [16-message-search](../docs/architecture/16-message-search.md) | [message-search](specs/message-search/spec.md) |
| [16-task-contract-handoff](../docs/architecture/16-task-contract-handoff.md) | Historical DAG design |
| [17-orchestrator-plan-review](../docs/architecture/17-orchestrator-plan-review.md) | [orchestrator](specs/orchestrator/spec.md) |
| [18-runtime-guardrails-and-hitl](../docs/architecture/18-runtime-guardrails-and-hitl.md) | [runtime-guardrails](specs/runtime-guardrails/spec.md) |
| [19-pause-stop-and-long-tools](../docs/architecture/19-pause-stop-and-long-tools.md) | [runtime-guardrails](specs/runtime-guardrails/spec.md) |
| [20-local-sandbox-hardening](../docs/architecture/20-local-sandbox-hardening.md) | [platform-security](specs/platform-security/spec.md) |
| [21-sandbox-abstraction-and-search-tools](../docs/architecture/21-sandbox-abstraction-and-search-tools.md) | [tools](specs/tools/spec.md) |
| [22-external-agent-providers](../docs/architecture/22-external-agent-providers.md) | [external-agent-providers](specs/external-agent-providers/spec.md) |
| [23-skills-management](../docs/architecture/23-skills-management.md) | [skills-management](specs/skills-management/spec.md) |
| [24-workflow-orchestration](../docs/architecture/24-workflow-orchestration.md) | [workflow-orchestration](specs/workflow-orchestration/spec.md) |
| [25-agent-first-workflow-canvas](../docs/architecture/25-agent-first-workflow-canvas.md) | [workflow-orchestration](specs/workflow-orchestration/spec.md) |
| [26-conversation-default-workflow-dispatch](../docs/architecture/26-conversation-default-workflow-dispatch.md) | [orchestrator](specs/orchestrator/spec.md) |
| [27-conversation-at-mention](../docs/architecture/27-conversation-at-mention.md) | [orchestrator](specs/orchestrator/spec.md) |
| [28-inter-agent-output](../docs/architecture/28-inter-agent-output.md) | [tools](specs/tools/spec.md) |
| [29-parallel-worktree-and-interaction](../docs/architecture/29-parallel-worktree-and-interaction.md) | [delegated-worktree](specs/delegated-worktree/spec.md) |
| [30-chat-ui-and-multimodal](../docs/architecture/30-chat-ui-and-multimodal.md) | [frontend](specs/frontend/spec.md) |
| [31-shared-chat-history](../docs/architecture/31-shared-chat-history.md) | [conversation-context](specs/conversation-context/spec.md) |
| [32-long-context](../docs/architecture/32-long-context.md) | [conversation-context](specs/conversation-context/spec.md) |

## Technology

- Next.js 16 App Router + React 19
- TypeScript strict mode
- FastAPI with Python `sqlite3` for backend persistence
- WebSocket for application stream transport with EventBus replay and REST snapshot recovery
- Python LangGraph for Orchestrator control flow inside the FastAPI AgentRunner
- Zustand + Immer for client state
- Python adapter SDKs include `anthropic` and `openai`
- Desktop shell: Electron 33

## Rules

- UI MUST not call LLM SDKs directly.
- Adapter code MUST not write database rows directly except through documented event translation boundaries.
- Tools MUST enforce workspace path isolation and command safety before side effects.
- Specs and code MUST be updated together for entity, event, adapter, tool, persistence, and security contract changes.
