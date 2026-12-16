## ADDED Requirements

### Requirement: Workflows SHALL support implicit entry and terminal nodes

A nonempty acyclic workflow SHALL use forward roots as entries when it has no start node. Without output nodes, its forward leaves SHALL provide terminal results. Loop repeat edges SHALL be excluded from both calculations.

#### Scenario: An Agent-only graph has multiple branches
- **WHEN** a workflow with only Agent nodes is started with user input
- **THEN** its entry Agents receive the input
- **AND** downstream Agents receive completed upstream context.

#### Scenario: A parent invokes an Agent-only workflow
- **WHEN** the child completes without explicit output nodes
- **THEN** the parent receives the text and artifact references produced by the child's terminal nodes.

### Requirement: Agent nodes SHALL support runtime overrides

Agent nodes MAY override the model, provider options and approval mode. The adapter SHALL use the merged effective options within the existing workspace policy. Native continuation SHALL use those effective options, and fallback execution SHALL inherit from the fallback Agent and conversation. Probe results SHALL expose effort levels advertised or supported by the driver.

#### Scenario: A downstream node requests thread reuse with another effort level
- **WHEN** the workflow invokes the same Agent with a changed reasoning effort
- **THEN** native continuation distinguishes the two configurations
- **AND** the Agent's persisted defaults remain unchanged.

### Requirement: Workflows SHALL be reusable across conversations

An explicitly selected workflow SHALL be stored on the new conversation and its referenced Agents included in membership. The library SHALL provide one optional global default. A duplicate MAY atomically bind to a conversation and SHALL receive fresh execution trigger state.

#### Scenario: Multiple conversations launch the same definition
- **WHEN** separate conversations run the same workflow concurrently
- **THEN** their runs use each conversation's workspace and independent native thread bindings.

### Requirement: The application SHALL expose the external Agent catalog

The provider API and workflow initialization snapshot SHALL expose enabled provider instances and their eligible external Agents. An unbound enabled instance SHALL be selectable and its ensure operation SHALL return the same existing or newly created Agent on repeated requests.

#### Scenario: An enabled local provider is configured without an Agent
- **WHEN** the client reads the catalog and requests an Agent for that provider
- **THEN** the catalog first exposes the unbound instance
- **AND** subsequent reads contain its bound Agent.
