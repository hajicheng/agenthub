## Why

Agents need bounded access to peer results, event-driven waits and parallel assignments. See [28-inter-agent-output.md](../../../docs/architecture/28-inter-agent-output.md).

## What Changes

- Add scoped discovery, redacted reads and waits through ToolRegistry and local MCP.
- Extend sequential delegation with explicit async dispatch, deadline fallback and coalesced follow-ups.
- Share JSON Schema validation between workflow nodes and run submissions.

## Impact

Extends the lead-agent-sequential-delegation change. Preserves default synchronous dispatch, workspace policies and individual approval. Adds SQLite migrations and an additive StreamEvent.
