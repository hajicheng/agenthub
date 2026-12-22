# External Agent Providers

## Purpose

Connect local provider instances to the shared agent runtime.

Design references include [22-external-agent-providers](../../../docs/architecture/22-external-agent-providers.md).

## Requirements

### Requirement: Provider instance configuration

Each instance SHALL retain its driver and isolated configuration. Probes MUST report availability and supported model options without exposing credentials.

#### Scenario: Two instances share a driver
- **WHEN** one instance changes its endpoint or credentials
- **THEN** the other instance retains its original configuration and session scope.

### Requirement: Native session boundaries

Drivers SHALL translate native events into StreamEvent, isolate native sessions by execution scope and route tool permissions through workspace policy.

#### Scenario: Workflow uses the same agent as chat
- **WHEN** a workflow node starts with a provider that supports resume
- **THEN** the node cannot resume the ordinary chat thread or inherit its approvals.
