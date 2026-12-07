# Design

## Context

The React Flow editor in `src/components/workflow/` edits a Zustand document with browser-local persistence. Phase 0 provides a reusable WebSocket client, FastAPI port discovery, a local origin policy, and the global EventBus channel. AgentRunner currently needs a conversation and a trigger message. External session leases and persistence are keyed by conversation and agent, with provider identity and configuration used for continuation.

## Goals / Non-Goals

- Phase 1 delivers the Spec 24 workflow canvas, durable DAG execution, and a conversation entry point.
- Spec 24 schedules worktrees and richer execution features for later phases. Existing group-chat delegation continues through the current AgentRunner and LangGraph path.

## Decisions

### Conversation and workspace ownership

The proposed chat behavior is an explicit run action. Binding selects a default workflow for that action. Ordinary send keeps its current behavior. An unbound standalone run creates one managed conversation with the workflow name so messages, approvals, and artifacts have an existing persistence and UI path. Configure its workspace using the same validation as a user-created conversation. Reuse the managed conversation for subsequent attempts in that run.

An existing conversation supplies its own effective workspace and approval policy. Reject a request that combines a conversation with a conflicting workspace path. Record workflow-trigger messages and agent runs using existing persistence. Keep implicit context between parallel nodes isolated, and pass upstream context through the workflow checkpoint and templates. Suppress ordinary chat queue continuation and automatic recovery for workflow-owned attempts so the workflow scheduler owns their lifecycle.

### Canvas authority and replay

Place library CRUD behind REST and canvas commands behind `/api/ws/workflows/{workflowId}`. Reuse the phase 0 frame envelope, initialization gate, reconnect hooks, and connection send serialization. Use one persisted revision for graph and metadata edits. A node or edge operation is an upsert or delete keyed by element ID. Node deletion also removes incident edges. Apply a validated batch in a single transaction and broadcast accepted operations. Check the bounded operation-ID cache before the base revision to handle an acknowledgement lost in transit. Reserve the server's 409 response for a real revision conflict and surface it in the editor.

Keep local undo and redo within the editor. Distinguish selection and drag measurements from persisted data, coalesce pending edits over the Spec 24 batching window, and associate each sent batch with the current connection generation. Subscribe before capturing the initialization snapshot and discard notices covered by that snapshot. Reconnect refills the base graph and runtime state while retaining edits that still need acknowledgement.

### Scheduler and scoped agent execution

Wrap AgentRunner at its existing service boundary with workflow run ID, node ID and attempt, isolated context, and the selected session scope. Claim node attempts before invoking AgentRunner. Build graph dependencies and selected edges from the frozen snapshot, and commit terminal node state and output together with the updated run context. Resume from persisted successful checkpoints. A failed node halts new dispatch while active siblings can finish. Single-node debug records a separate attempt and marks dependent results stale only after success.

Key persistent native sessions and live process leases by scope. Validate explicit reuse against the ancestor relation, compatible Agent and provider identity, and parallel branch races. Keep one configured agent concurrency pool and serialize write-capable workflow work by canonical effective workspace path. Treat a provider as write-capable unless the current runtime guarantees it is read-only. Honor the node's tool configuration using the existing runtime policy. If a provider cannot enforce the requested restrictions, report that before execution.

### Runtime controls and projections

Route tool approval and question decisions through the existing AgentHub services with the original request IDs. Confirm each request belongs to the workflow and node attempt. Distinguish paused scheduling from blocking inside approvals and from cancellation. Account for approval time separately from a node's execution budget. Use existing steering and interruption APIs for active agent runs.

Use persisted run and node records for the canvas snapshot. Reuse persisted message parts, tool output and approval state for a reconnect. Coalesce high-frequency text and tool output updates before publishing canvas `node.event` notifications, using Spec 24's approximately 80 ms window. Publish workflow status summaries through the global event channel for the sidebar and background approval entry points.

## Risks / Trade-offs

- Restart can occur between claiming a node and getting an AgentRunner outcome. Mark unfinished attempts interrupted and preserve their history. Resume creates a new attempt, which requires user confirmation of any external work already performed before interruption.
- An old client can retry an edit after the in-memory deduplication window expires. Revision checks reject stale writes and the editor reports the conflict.
- External provider capabilities vary. Use MockAdapter for repeatable coverage and verify Codex, Claude Code and DSH separately on a host with configured instances.

## Migration Plan

Back up the database before migration testing. Make bootstrap idempotent and exercise the migration against old schema fixtures, including the SQLite provider-session table rebuild and foreign keys. Import saved browser graphs using stable IDs and retain the source until the server acknowledges them. Verify rollback with the pre-upgrade database backup because an older runtime cannot interpret workflow state or multiple native bindings in a conversation.
