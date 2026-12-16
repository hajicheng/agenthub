## ADDED Requirements

### Requirement: Lead agents SHALL opt in to concurrent assignments

Explicit mode=async assignments SHALL run independently after individual authorization. The default synchronous path SHALL return the child result to the same tool loop or downgrade to asynchronous delivery on timeout.

#### Scenario: A model requests two async tasks in one response
- **WHEN** the two assignments are approved
- **THEN** each child uses its own task ID, isolated context and durable request identity.
- **AND** completing one child does not override another child's state in the same message.

#### Scenario: A parent inspects a result
- **WHEN** the originating lead or its queued continuation acknowledges a task
- **THEN** suppress that ID from any pending wake without removing other tasks.
- **AND** publish queue changes for the run that owns the updated queue item.

#### Scenario: A lead cancels a branch
- **WHEN** a task has active and completed descendants
- **THEN** cancel running descendants, dispose of pending notifications and preserve completed summaries.
