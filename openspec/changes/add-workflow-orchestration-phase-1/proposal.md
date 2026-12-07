# Proposal

## Why

The workflow canvas stores drafts in the browser and cannot execute them. Phase 1 of Spec 24 makes workflows reusable across conversations and gives the canvas a durable execution and recovery path.

## What Changes

- Move the workflow library into SQLite, import existing browser drafts, and synchronize canvas edits over the workflow WebSocket with revision checks.
- Execute start, agent, condition, and output nodes through a durable DAG scheduler. Reuse AgentRunner for agent calls, tools, and approvals.
- Support pause, resume, cancel, steering, and single-node debugging with isolated native threads, execution history, and restart recovery.
- Add conversation binding and explicit workflow launch, with a managed conversation for standalone runs so their workspace, approvals, messages, and artifacts have a durable owner.

## Capabilities

### New Capabilities

- `workflow-orchestration` covers the workflow library, canvas synchronization, execution, and recovery.

### Modified Capabilities

- `persistence` gains workflow state, conversation binding, and scoped provider sessions.

## Impact

The change spans FastAPI SQLite bootstrap, AgentRunner and external session management, workflow WebSocket and library routes, and the existing React Flow editor and chat UI. It uses the installed dependencies and the workspace and approval policies already enforced by AgentHub.
