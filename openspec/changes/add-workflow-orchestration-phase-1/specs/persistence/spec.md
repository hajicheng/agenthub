# Persistence Delta

## ADDED Requirements

### Requirement: SQLite SHALL persist workflow definitions and execution state

Bootstrap SHALL create `workflows`, `workflow_runs`, and `workflow_node_runs` as defined by Spec 24, and add nullable `conversations.workflow_id` using `ON DELETE SET NULL`. Workflow revisions, run snapshots, and individual node attempts SHALL survive backend restart.

#### Scenario: A database predates workflows
- **WHEN** the backend opens an existing database
- **THEN** the migration retains existing conversations, messages, runs, and native session bindings
- **AND** all existing conversations have an empty workflow binding.

#### Scenario: A workflow is deleted
- **WHEN** a user deletes a workflow with a bound conversation and no active execution
- **THEN** its binding is cleared and the conversation remains accessible.

### Requirement: SQLite SHALL scope native session bindings

The native session uniqueness key SHALL include `session_scope_key` alongside conversation ID, agent ID, and provider instance ID. Existing bindings SHALL migrate to scope `conversation`. The provider runtime SHALL use the corresponding scope when reading, writing, invalidating, and leasing a native session.

#### Scenario: An existing conversation continues a native session after upgrade
- **WHEN** its agent starts a normal turn
- **THEN** it uses the previously persisted native thread in scope `conversation` if its continuation key still matches.

#### Scenario: The same provider agent runs in two nodes within one conversation
- **WHEN** both nodes create independent native bindings
- **THEN** SQLite retains both bindings and leaves the normal conversation binding available for chat.
