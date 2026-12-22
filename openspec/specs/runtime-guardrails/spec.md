# Runtime Guardrails

## Purpose

Control running and suspended agent work across turns and restarts.

Design references include [18-runtime-guardrails-and-hitl](../../../docs/architecture/18-runtime-guardrails-and-hitl.md), [19-pause-stop-and-long-tools](../../../docs/architecture/19-pause-stop-and-long-tools.md).

## Requirements

### Requirement: Run protection

AgentRunner SHALL enforce configured token and repeated-call limits and repair dangling tool calls before replay.

#### Scenario: Repeated tool loop
- **WHEN** a run reaches its configured loop limit
- **THEN** the runner interrupts the loop instead of issuing the same call indefinitely.

### Requirement: Steering and follow-up

The runner SHALL distinguish steering at the next safe boundary from queued follow-up after a run. Durable approval waits MUST survive restart and remain subject to required human review.

#### Scenario: Restart during approval
- **WHEN** a pending approval is restored
- **THEN** the operation remains gated until an authorized decision and completed effects are not replayed.

### Requirement: Stop barrier

Stopping SHALL flush buffered message parts and settle foreground command cleanup before finalizing the run.

#### Scenario: Edit during execution
- **WHEN** an edit replaces an active turn
- **THEN** the replacement waits for the stop barrier before starting work in the same workspace.
