# Workflow Orchestration

## Purpose

Execute reusable visual graphs through conversation workspaces.

Design references include [24-workflow-orchestration](../../../docs/architecture/24-workflow-orchestration.md), [25-agent-first-workflow-canvas](../../../docs/architecture/25-agent-first-workflow-canvas.md).

## Requirements

### Requirement: Graph validation and execution

The engine SHALL persist revisioned graphs, validate a nonempty acyclic forward graph excluding loop repeat edges and execute nodes after their prerequisites. Without explicit start or output nodes, roots and leaves serve as entries and results.

#### Scenario: Agent-only graph
- **WHEN** the user runs two connected agent nodes
- **THEN** the first receives user input and the second receives upstream context. Its terminal output is available to the calling workflow.

### Requirement: Scoped agent execution

Agent nodes SHALL use AgentRunner, the conversation workspace and node-scoped sessions. Effective model, effort and approval overrides MUST respect workspace policy.

#### Scenario: Concurrent branches
- **WHEN** two nodes use the same native agent
- **THEN** their sessions remain separate and pending approvals remain associated with the requesting node.

### Requirement: Reusable workflow and run control

The canvas SHALL persist reusable definitions independently of conversation bindings. Runs MUST retain checkpoints and expose cancellation and approval controls.

#### Scenario: Restart at a review boundary
- **WHEN** a waiting run is recovered
- **THEN** the stored checkpoint identifies pending work without repeating completed nodes or implicitly granting approval.
