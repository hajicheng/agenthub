## Why

Workflow authors need to run Agent graphs without placeholder nodes, configure external runtime options per node, and reuse saved workflows across conversations.

## What Changes

- Publish supported model effort levels through provider probes and apply node-level runtime overrides.
- Infer graph entries and terminal results when explicit start and output nodes are absent.
- Expose a global workflow default, atomic workflow duplication with optional conversation binding, and an external Agent catalog with on-demand binding.

## Capabilities

### Modified Capabilities

- `workflow-orchestration` gains Agent-first execution and shared workflow API contracts.
- `persistence` stores a nullable global default workflow reference.

## Impact

Touches FastAPI workflow execution, external providers, settings and conversation endpoints, workflow snapshots, SQLite bootstrap, and provider bridge workers. The canvas and new-conversation interaction are later phases of [Spec 25](../../../docs/architecture/25-agent-first-workflow-canvas.md).
