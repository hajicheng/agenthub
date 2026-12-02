## ADDED Requirements

### Requirement: Runs SHALL support safe stop, pause and rollback
Runs SHALL implement Spec 19 completely, including a bounded finalizing barrier, durable pause/resume with child coordination, buffer flush, automatic interrupted titles, atomic rollback, checkpoint context inheritance and isolated Langfuse observations.

#### Scenario: Stop followed by a new turn
- **WHEN** the user stops a streaming command and immediately starts another turn
- **THEN** the old process tree is reclaimed and partial text and logs are persisted before the new adapter starts.

#### Scenario: Pause then resume
- **WHEN** a run is paused and resumed
- **THEN** completed steps are reused, pending approvals are revalidated and execution phases share the original trace.

#### Scenario: Long command moves to background
- **WHEN** a running Bash command is handed off
- **THEN** the existing process continues under independent persistent task ownership, with bounded logs and conversation-scoped cancellation.

#### Scenario: Cancel an edit
- **WHEN** rollback is requested for an edited or regenerated run
- **THEN** the original messages and artifacts are restored atomically and all clients reconcile via SSE.
