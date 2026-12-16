## ADDED Requirements

### Requirement: SQLite SHALL retain run outputs and delegation delivery

Bootstrap SHALL migrate existing databases without dropping run data, add output_schema_json and structured_output_json to agent_runs, and store delegated_tasks linked to conversation, parent and unique child. The local read setting SHALL default to enabled.

#### Scenario: An older database is reopened
- **WHEN** bootstrap runs repeatedly
- **THEN** existing run states are preserved and missing structured outputs remain SQL NULL.

#### Scenario: The server stops with a pending wake
- **WHEN** a completed parent has an unconsumed queue notification on recovery
- **THEN** start a follow-up when the conversation becomes idle and consume the notification once.
