# Delegated Worktree

## Purpose

Define how delegated agents isolate concurrent Git edits, retain review evidence and clean up their checkouts.

Design references include [29-parallel-worktree-and-interaction](../../../docs/architecture/29-parallel-worktree-and-interaction.md).

## Requirements

### Requirement: Explicit isolation

Delegation SHALL share the workspace by default. Explicit worktree isolation MUST validate a repository root and safe base ref (default HEAD) without falling back to shared execution.

#### Scenario: Parallel changes
- **WHEN** two isolated tasks edit the same path
- **THEN** each runs on its own branch and checkout with tools, approvals and provider paths restricted to that checkout.

### Requirement: Review and cleanup

Completion, failure and cancellation SHALL record change metadata and a bounded diff before settlement. Cleanup MUST be restricted to the owning parent lineage and settled work.

#### Scenario: Parent reviews a task
- **WHEN** the authorized parent retrieves the diff and requests cleanup
- **THEN** the checkout is removed and the branch remains available for review.
