# Spec Delta

## Purpose
Prevent delegated agents from overwriting each other while preserving their changes for review.

## ADDED Requirements

### Requirement: Delegated checkout ownership
delegate_task SHALL default isolation to shared and accept worktree with optional worktreeBaseRef defaulting to HEAD. It MUST reject invalid or option-like refs and non-repository workspaces without fallback.

#### Scenario: Concurrent edits
- **WHEN** two isolated delegates edit the same file
- **THEN** each uses its own agenthub/task-<safe_task_id> branch and checkout, leaving the parent clean

#### Scenario: Invalid workspace
- **WHEN** isolation is requested outside Git
- **THEN** the tool reports Worktree isolation requires a Git repository workspace

### Requirement: Run boundaries
Tools, approvals and providers SHALL use the isolated cwd and preserve workspace restrictions, with sandbox full capped at auto and provider scope delegate:<task_id>.

#### Scenario: Path traversal
- **WHEN** a file tool resolves outside its checkout
- **THEN** access is denied

### Requirement: Terminal evidence and cleanup
Completion, failure and abort SHALL collect a commit, changed files, statistics and a 20 KiB bounded patch with truncation flag before settlement. task_status, list_agent_runs and summary SHALL expose worktree metadata.

#### Scenario: Long patch
- **WHEN** an authorized caller requests read_agent_output view diff with textOffset
- **THEN** pages within the 30 KB budget reconstruct the full patch

#### Scenario: Explicit cleanup
- **WHEN** the owner calls worktree_cleanup on a settled task
- **THEN** the managed directory is removed and the branch remains available
