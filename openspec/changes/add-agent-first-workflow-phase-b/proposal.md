## Why

Spec 25 Phase A provides the server contracts for building and running Agent-first workflows. The canvas needs to let users work directly with that external Agent catalog and node configuration.

## What Changes

- Start new workflows on a blank canvas with quick external Agent insertion.
- Add a branded external Agent menu and a dock for prompt, runtime overrides, and node execution.
- Move advanced controls and logs behind an explicit action for Agent nodes.
- Expose the global default and conversation-specific copies from the workflow editor.

## Capabilities

### New Capabilities

- `agent-first-workflow-canvas` defines Phase B canvas interactions.

## Impact

The workflow frontend consumes the Phase A REST and WebSocket contracts. The existing canvas toolbar and conversation creation flow continue to use their current entry points.
