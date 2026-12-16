# Design

## Context
Workflow nodes already isolate Git checkouts. Async delegates share a conversation directory.

## Goals / Non-Goals
Support sync and async isolation without changing shared defaults. Exclude module two messaging and follow-up tools.

## Decisions
Share the repository lock and coordinator with Workflow via a compatible import. Validate local refs and resolve a commit before creating worktrees/delegated/<conversation>/<task> under the data directory. Store worktree_path on agent_runs and isolation, worktree_path, worktree_branch, worktree_base_commit and worktree_result_json on delegated_tasks. Resolve all run paths before tool or provider execution. Collect in a worker thread before the settlement transaction. Read full patches from immutable Git endpoints.

## Risks / Trade-offs
Keep branches for recovery. Restrict cleanup to owned terminal tasks after processes exit, retry transient Windows locks and preserve uncollected changes on errors. Worktrees share repository history and exclude uncommitted parent edits.
