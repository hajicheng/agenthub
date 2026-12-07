# Workflow Orchestration

## Purpose

Users can edit reusable workflow graphs, execute them in AgentHub workspaces, and recover their execution state after reconnecting or restarting the backend.

## ADDED Requirements

### Requirement: The workflow library SHALL persist reusable canvas graphs

The application SHALL support listing, creating, copying, importing, exporting, renaming, and deleting workflow definitions. The server SHALL own each saved graph and revision.

#### Scenario: A user upgrades from the browser-only canvas
- **WHEN** the canvas opens with previously saved local workflows
- **THEN** the application imports them without overwriting existing server workflows
- **AND** it retains local source data until the server acknowledges a successful import.

### Requirement: Canvas sessions SHALL synchronize through revisioned operations

The workflow WebSocket SHALL initialize with the workflow, revision, run state, node attempts, and agent and provider choices. Canvas batches SHALL include a client operation ID and base revision, and a successful batch SHALL increment the revision once and broadcast its accepted changes.

#### Scenario: Two tabs send changes against one revision
- **WHEN** a batch arrives with a base revision older than the current revision
- **THEN** the server reports a conflict and preserves the current graph
- **AND** the client refreshes its base and preserves edits pending user resolution.

#### Scenario: An acknowledgement is lost during disconnect
- **WHEN** the client reconnects and retries an accepted batch with the same operation ID
- **THEN** the server returns the recorded revision for that batch without applying it again
- **AND** the client only acknowledges operations from its current connection generation.

### Requirement: Workflow runs SHALL resolve a workspace through a conversation

A bound run SHALL inherit the chosen conversation's effective workspace and approval policy. A standalone run SHALL have an AgentHub-managed conversation with a sandbox workspace or a user-selected local workspace that passes existing path validation. Every run SHALL freeze its graph and input on creation.

#### Scenario: A user launches from a bound chat
- **WHEN** the user explicitly runs the bound workflow with a prompt
- **THEN** the resulting run is associated with that conversation and uses its workspace and policy.

#### Scenario: A user sends a normal chat message
- **WHEN** the conversation has a workflow binding and the user uses the ordinary send action
- **THEN** AgentHub routes the message through the usual chat flow.

### Requirement: Executable graphs SHALL be valid DAGs

Before scheduling a full run, AgentHub SHALL validate node types, agents, condition branches, required graph entry points, reachable nodes, and acyclicity. Agent nodes SHALL be able to reference completed upstream results, and conditions SHALL use bounded expression evaluation with the allowed operations from Spec 24.

#### Scenario: A node references a skipped result
- **WHEN** a template references a skipped node output
- **THEN** the template uses its explicit default if supplied
- **AND** a missing required value produces a meaningful error before the agent starts.

#### Scenario: Condition branches merge
- **WHEN** all predecessors of a join have completed or been skipped
- **THEN** the join runs if at least one predecessor reached it through an active edge
- **AND** a join with no active incoming edge is skipped.

### Requirement: Concurrent agent nodes SHALL preserve execution isolation

Parallel nodes SHALL have separate agent runs, command scopes, and native conversation threads by default. AgentHub SHALL bound agent concurrency and serialize write-capable runs sharing the same effective workspace. Explicit thread reuse SHALL be limited to compatible ancestors and SHALL reject parallel consumers of the same thread.

#### Scenario: Parallel nodes use the same external agent
- **WHEN** two eligible nodes select the same provider-backed Agent without explicit thread reuse
- **THEN** each has an independent native session binding and cancel scope.

#### Scenario: Parallel nodes target the same directory
- **WHEN** two write-capable agent nodes target the same effective workspace path
- **THEN** one waits for the workspace write lock while the other runs.

### Requirement: Runs SHALL expose execution controls and approvals

The canvas SHALL show node states, buffered logs, decisions awaiting approval, and run results. Pause SHALL prevent new dispatch, cancel SHALL interrupt targeted active runs and await cleanup, and steering SHALL use the active agent's existing runtime input support. Approval decisions SHALL reuse the existing policy and request IDs.

#### Scenario: A node needs approval to proceed
- **WHEN** a node requests human input or approval for a tool
- **THEN** the canvas shows the pending request and the node enters `waiting_approval`
- **AND** its execution timeout excludes the interval awaiting the decision
- **AND** the node continues through AgentHub's existing approval service after resolution.

### Requirement: Workflow execution SHALL recover durable checkpoints

Run creation, single-node execution requests, and approval responses SHALL be idempotent. Node attempts SHALL be claimed before dispatch and their final state and downstream context SHALL commit together. Restart SHALL mark unsettled runs interrupted and preserve completed checkpoints for explicit resume.

#### Scenario: A run resumes after an interruption or failure
- **WHEN** the user resumes an interrupted or failed run
- **THEN** completed and skipped nodes retain their recorded results
- **AND** unfinished work receives new attempts against the frozen graph.

#### Scenario: A user reruns an individual node
- **WHEN** the user submits `node.run` for a node with an existing run
- **THEN** AgentHub preserves the previous attempt and runs the selected node only
- **AND** successful completion marks downstream results stale until the user resumes or reruns them.

#### Scenario: A canvas reconnects during execution
- **WHEN** the user reconnects or refreshes while a workflow is executing
- **THEN** the canvas restores the active or latest run, node attempts, and outstanding approvals
- **AND** live events continue after the snapshot.
