## ADDED Requirements

### Requirement: Output notifications SHALL identify the submitting run

The server SHALL publish run.output_submitted with conversationId, timestamp and runId only after a valid submission is committed. The event MUST NOT contain the submitted JSON.

#### Scenario: A waiter subscribes before submission
- **WHEN** the target submits valid JSON
- **THEN** the waiter can read the committed output under the same access and byte limits as other reads.
