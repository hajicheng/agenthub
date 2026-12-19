# Conversation Context

## Purpose

Defines cross-run history serialization, pinned message injection, and context compaction. Detailed context rules live in `specs/13-conversation-context.md`.

## Requirements

### Requirement: Custom agents SHALL receive bounded chat history

CustomAgentAdapter runs MUST receive serialized conversation history within a model-aware token budget for ordinary user turns.

#### Scenario: Conversation has long history
- **WHEN** AgentRunner builds adapter input
- **THEN** it trims history to fit the model context window and output reserve.

### Requirement: SDK agents SHALL use session resume plus summaries

Claude Code and Codex adapters SHALL rely on SDK session continuation and may receive AgentHub context summaries prefixed to new user prompts.

#### Scenario: Codex session continues
- **WHEN** a conversation already has a cached Codex thread id
- **THEN** CodexAdapter resumes the thread instead of replaying full chat history.

#### Scenario: A mentioned peer answered between native turns
- **WHEN** an external agent resumes ordinary chat after another agent answered in the same conversation
- **THEN** it receives bounded, attributed peer replies and their questions, excluding private reasoning and raw tool data.
- **AND** after successful delivery, consecutive turns on that native thread skip the delivered replies.

#### Scenario: A peer reply exceeds the handoff budget
- **WHEN** an intact reply does not fit after accounting for native context, current input, attachments and working space
- **THEN** the handoff includes coverage and retrieval instructions for the existing read_agent_output messages view.
- **AND** the serialized handoff estimate stays within the available budget and 64000 UTF-8 bytes.

#### Scenario: Codex supports native history injection
- **WHEN** Codex acknowledges thread/inject_items
- **THEN** only the current request is sent as the turn input.

#### Scenario: Native delivery fails
- **WHEN** the Codex history injection request fails
- **THEN** only an unknown-method response permits inline fallback.
- **AND** ambiguous delivery requires a fresh native thread before retry.

### Requirement: Pinned messages SHALL be preserved in context

Pinned messages MUST remain available to context construction even when older unpinned history is summarized or trimmed.

#### Scenario: User pins a message
- **WHEN** context is built after compaction
- **THEN** the pinned message is represented separately from the summary.

### Requirement: Sub-agent prompts SHALL not duplicate global history

Orchestrator-dispatched child runs MUST use their isolated task prompt and skip generic conversation history injection.

#### Scenario: Orchestrator dispatches a child task
- **WHEN** `overridePrompt` is set
- **THEN** AgentRunner does not call `buildHistoryFor` for that child run.

### Requirement: Context compaction SHALL clear SDK sessions

Compacting conversation history MUST clear SDK session caches whose internal state no longer matches the database history.

#### Scenario: Conversation is compacted
- **WHEN** compaction writes a new summary and deletes old messages
- **THEN** Claude Code and Codex session ids for that conversation are cleared.


### Requirement: New turns SHALL inherit interrupted tool evidence

The next top-level turn for the same agent SHALL inherit bounded paired assistant/tool evidence from the immediately prior aborted/paused/interrupted checkpoint, including completed run_steps and partial text, unless superseded by a context summary. It SHALL repair dangling calls without duplicating text bubbles.

#### Scenario: A user sends continue after two completed reads and an interruption
- **WHEN** a user sends continue after two completed reads and an interruption
- **THEN** the next provider payload contains both reads and their results within the history budget.

### Requirement: Recent image history

Built-in vision models SHALL receive up to four images across the latest three image-bearing user turns, estimated at 1200 tokens each. Older images retain text references.

#### Scenario: A user sends a screenshot
- **WHEN** a user sends a supported screenshot without text
- **THEN** the next vision turn includes the screenshot within budget.
