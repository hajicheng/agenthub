# Tasks

## 1. SQLite and Provider Sessions

- [x] 1.1 Add workflow bootstrap tables and nullable conversation binding. Verify a pre-upgrade SQLite fixture retains conversation, message, run and workspace data, with valid foreign keys after two bootstrap runs.
- [x] 1.2 Migrate provider session uniqueness and apply the scope to database queries, live leases and cache keys. Verify that existing chat sessions resume and parallel workflow scopes bind different native sessions for the same Agent.
- [x] 1.3 Add repository operations for library CRUD, graph revisions, idempotent run creation and node attempt transitions. Verify duplicate keys, stale revisions, checkpoint transactions and conversation unbinding after deletion.
- [x] 1.4 Update the core entity, database and provider session specs to reflect the migration and scoped native session contract. Verify all documented fields match the runtime schema.

## 2. Workflow Runtime

- [x] 2.1 Validate graph topology, condition handles, agent selection, and explicit thread reuse. Verify cycles, unreachable nodes, ancestor checks, and reuse conflicts across parallel branches.
- [x] 2.2 Implement safe templates and condition evaluation and connect start and output node execution to persisted workflow input and results. Verify default values, absent inputs, branch activation, join behavior and disallowed expressions.
- [x] 2.3 Run agent nodes through AgentRunner with isolated context, durable ownership, separate cancellation, and concurrency and workspace write limits. Verify serial and parallel workflows with MockAdapter and ensure normal IM runs still use the conversation scope.
- [x] 2.4 Implement run controls, approval time accounting, and durable restart recovery. Verify cancellation cleanup, no new dispatch while paused, failed-node resume, and successful node rerun marking descendants stale.

## 3. Transport and Canvas Persistence

- [x] 3.1 Implement workflow library routes and the workflow WebSocket handshake, commands and broadcasts with serialized frame delivery. Verify handshake state, revision conflict, same-operation retry, run and approval ownership, and multi-client updates.
- [x] 3.2 Connect the existing editor through the workflow WebSocket adapter, batch edits, import browser drafts, and handle reconnect and stale callbacks. Verify that a lost acknowledgement does not duplicate edits and that conflicts preserve the user's pending edits.
- [x] 3.3 Implement run and node snapshots, canvas log batching, and global status projection. Verify that reconnect and refresh recover current logs, execution states and pending approvals.

## 4. Run Controls and Conversation Entry Point

- [x] 4.1 Add canvas run, pause, resume, cancel, and single-node actions, plus node status, logs, and approval controls. Verify the full controls flow using a deterministic mock workflow in the browser.
- [x] 4.2 Add conversation workflow selection and launch according to the confirmed chat behavior. Verify a bound run inherits the chat's workspace and policy, and a standalone run owns its messages, approvals and artifacts through a managed conversation.
- [x] 4.3 Update the workflow and frontend transport docs with the final user flow, recovery behavior, and runtime message contract. Verify the canonical requirements match the actual UI and API behavior.

## 5. Cross-System Acceptance

- [x] 5.1 Run frontend type checking, lint and tests, plus backend migration, runtime, WebSocket and IM regression tests. Verify the mock workflow runs end to end and recovers after a backend restart and browser refresh.
- [ ] 5.2 Run the Spec 24 Codex, Claude Code and DSH workflow against configured local providers and verify native thread, approval, workspace and reconnect behavior. Record which providers were verified and any unavailable prerequisites.

The MockAdapter and Chromium acceptance path passed, including SQLite migration, restart recovery, approvals, graph conflicts, and canvas refresh. The local project database has no enabled Codex, Claude Code, or DSH provider instances, and no DSH executable was found on PATH, so task 5.2 remains open.
