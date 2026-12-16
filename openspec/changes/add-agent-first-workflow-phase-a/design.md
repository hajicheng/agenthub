## Context

Spec 24 already provides revisioned workflow definitions and execution through AgentRunner. Spec 25 Phase A extends the existing paths.

## Decisions

- Freeze the optional model, provider options, and approval mode with each node attempt. Merge options for the adapter and use effective model and options for native continuation. Clear those overrides when switching to a fallback Agent.
- Use the workflow checkout for file operations and approval previews. Sandbox conversations retain sandbox controls, and a worktree request for full approval uses automatic review.
- Infer entries and terminal results from forward edges if the corresponding explicit node type is absent. Preserve reachability checks from explicit start nodes and aggregate terminal results for nested runs.
- Store the default workflow as a nullable foreign key. Perform duplicate-and-bind and ensure-agent operations in write transactions.
- A conversation with an explicit workflow includes its referenced Agents and uses the existing group conversation lead when required. Each launch inherits the bound conversation workspace and keeps its own native session scope.
