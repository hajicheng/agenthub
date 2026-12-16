# Proposal

## Why
Parallel delegates can overwrite the same files and contend for the same Git index.

## What Changes
Opt in to one Git worktree per delegated task. Route execution and review there, collect terminal commits, expose paginated patches and allow explicit cleanup.

## Capabilities
### New Capabilities
- `delegated-worktree` covers checkout ownership, execution, evidence and cleanup.

### Modified Capabilities
None.

## Impact
Python runner, built-in and MCP tools, workflow coordinator, additive SQLite migration and tests. Requires local Git for isolated tasks only.
