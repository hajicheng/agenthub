## ADDED Requirements

### Requirement: Agents SHALL read bounded peer outputs

Registry and MCP SHALL expose safe list_agent_runs, read_agent_output and wait_agent_run for existing local conversations. Cross-conversation access SHALL default on and respect the settings switch.

#### Scenario: A caller requests long results
- **WHEN** summary, messages or activity exceeds its item or UTF-8 budget
- **THEN** redact credentials before slicing, keep a nonempty page within 30000 bytes and provide continuation coordinates.

#### Scenario: A caller waits
- **WHEN** an agent needs another run's result
- **THEN** subscribe before reading state, reject cycles and self waits, and clean up on completion, timeout or abort.

### Requirement: Lead agents SHALL support asynchronous delegation

Each assignment SHALL retain its own authorization. Synchronous calls remain sequential by default. Explicit async calls MAY share a response. A synchronous timeout SHALL switch to async delivery after at most 45 seconds.

#### Scenario: Multiple workers finish
- **WHEN** workers finish before the parent receives a wake
- **THEN** persist outcomes and merge task IDs into one queued follow-up for the lead.
- **AND** task_status, complete summary reads and task_cancel suppress further delivery within that parent lineage.

### Requirement: Runs SHALL support validated structured outputs

Workflow and delegated runs with outputSchema SHALL support submit_output with Draft 2020-12 validation and a 200000 byte limit.

#### Scenario: Submission is corrected
- **WHEN** a caller fixes an invalid field and submits a valid output
- **THEN** persist the value and publish run.output_submitted to wake untilOutput waiters.
