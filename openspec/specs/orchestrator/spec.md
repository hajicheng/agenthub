# Orchestrator

## Purpose

Defines the special agent workflow for routing conversations and delegating individual tasks. Detailed flow lives in [06-orchestrator-flow.md](../../../docs/architecture/06-orchestrator-flow.md).

## Requirements

### Requirement: Single-turn agent mentions

After explicit deploy and workflow commands, a user message SHALL route to the first valid mentioned agent, including agents outside the roster, without changing membership, workflow binding or dispatch mode. The server MUST validate and deduplicate explicit IDs, or match names in text order at whitespace boundaries, preferring conversation members and longer names. See Spec 27.

#### Scenario: Mention during a workflow
- **WHEN** a user mentions an agent while a bound workflow is active
- **THEN** the selected agent can reply directly without launching a second workflow.
- **AND** a mention targeting a different running chat agent cannot enter that agent's queue.

#### Scenario: Reusing a mentioned message
- **WHEN** the user regenerates a response
- **THEN** the first stored mention determines the responder.
- **AND** editing reparses mentions, so removing the last mention restores default routing.

### Requirement: Conversation workflow dispatch

Bound conversations SHALL dispatch messages through their workflow by default as described in Spec 26. Explicit commands and agent mentions take precedence. Unbound conversations and explicit chat sends retain ordinary responder routing.

#### Scenario: Bound conversation without an orchestrator
- **WHEN** the user sends or edits a message
- **THEN** the bound workflow receives the text, validated attachment IDs, reply parent and trigger message ID without requiring a group responder.

#### Scenario: Workflow already active
- **WHEN** a default workflow send encounters a queued, running or waiting_approval run in the conversation
- **THEN** the server returns HTTP 409 before storing the message and the composer retains the draft and offers cancellation via POST /api/workflows/runs/{run_id}/control.
- **AND** the conflict check, user message insert and workflow run creation share one SQLite write transaction.

#### Scenario: Ordinary chat in a bound conversation
- **WHEN** a top-level ordinary chat run is active and the user selects workflow mode
- **THEN** the composer retains chat controls and blocks workflow submission, and default workflow requests return HTTP 409.
- **AND** editing a message associated with an ordinary chat run preserves chat dispatch unless the user enters an explicit command.

### Requirement: Orchestrator SHALL be a normal Agent

The orchestrator MUST run through AgentRunner and an adapter like any other agent; it SHALL not have a separate service path.

#### Scenario: User starts a group task
- **WHEN** the conversation includes an orchestrator
- **THEN** AgentRunner executes it as an agent run
- **AND** uses orchestrator-specific prompts and tools.


### Requirement: Individual assignment approval

The lead SHALL retain its configured tools and receive delegate_task when eligible workers exist. Each assignment MUST validate membership, task text and conversation ownership of references before user review. Only approval starts a child with isolated history and explicit artifact references.

#### Scenario: Revision or rejection
- **WHEN** the user revises or rejects an assignment
- **THEN** the tool returns revision_requested with the saved feedback or rejected without starting a worker.

### Requirement: Idempotent delegation and delivery

The lead SHALL allow one synchronous assignment per response and multiple explicit async assignments with independent approvals. Replaying a message and tool call MUST reuse its task. Sync completion returns status, bounded summary, errors and artifact IDs. After at most 45 seconds unfinished work switches to async delivery.

#### Scenario: Several workers finish together
- **WHEN** multiple tasks finish before notification
- **THEN** SQLite commits each outcome with its summary and merges outstanding IDs into a queued lead follow-up. Confirmed or cancelled tasks are removed from pending delivery.

### Requirement: Cancellation propagation

Stopping a parent SHALL clear outstanding reviews and signal active descendants.

#### Scenario: Task cancellation
- **WHEN** the lead cancels a task with running descendants
- **THEN** descendants stop, pending notifications are withdrawn and completed summaries remain available.
