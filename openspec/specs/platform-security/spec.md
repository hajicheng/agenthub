# Platform Security

## Purpose

Defines cross-platform shell, path, sandbox, and process safety rules. Detailed platform notes live in [11-platform.md](../../../docs/architecture/11-platform.md).

## Requirements

### Requirement: Platform detection SHALL drive shell behavior

AgentHub MUST select shell command conventions and tool descriptions based on the current host platform.

#### Scenario: Host is POSIX
- **WHEN** AgentHub executes an AgentHub-managed bash command
- **THEN** it SHOULD use the user's login zsh/bash shell when available
- **AND** it MUST fall back to a POSIX-compatible shell invocation when the user shell cannot be resolved safely.

#### Scenario: Host is Windows
- **WHEN** bash-like tool descriptions are built
- **THEN** they use PowerShell-oriented examples and Windows blacklist language.

### Requirement: Path safety SHALL be platform-aware

Workspace path checks MUST handle case sensitivity, path separators, drive roots, and sensitive directories according to host platform.

#### Scenario: Windows path case differs
- **WHEN** a path differs only by drive-letter case
- **THEN** containment checks still evaluate correctly.

### Requirement: Command blacklist SHALL be shared

POSIX and Windows banned command patterns MUST be defined in one shared server security module and used by both tools and SDK approval bridges where applicable.

#### Scenario: Claude Code asks to run a banned command
- **WHEN** the Bash tool approval includes a matching command
- **THEN** the adapter denies the tool use.

### Requirement: Child processes SHALL be cleaned up

Long-running child processes spawned by tool or SDK boundaries MUST be aborted or terminated when the owning run or app shuts down.

#### Scenario: User aborts a run
- **WHEN** the run AbortSignal fires
- **THEN** active tool or SDK work receives cancellation.

### Requirement: SDK child process environment SHALL preserve required host basics

SDK child process environments MUST preserve required values such as PATH and HOME/USERPROFILE while applying adapter-specific isolation.

#### Scenario: Codex runs on Windows
- **WHEN** HOME is missing and USERPROFILE exists
- **THEN** the child env receives a HOME fallback.

### Requirement: AgentHub shell processes SHALL scrub inherited credentials

The environment policy SHALL strip credential variables before launching commands in both local and sandbox workspaces.

#### Scenario: A command starts in either workspace mode
- **WHEN** AgentHub builds the child environment
- **THEN** it removes credential names case-insensitively according to Spec 11 and preserves ordinary shell settings.

### Requirement: Workspace file operations SHALL enforce resolved boundaries and atomic replacement

Workspace access MUST validate resolved paths and serialize atomic file replacements within the applicable quota.

#### Scenario: A path traverses a link
- **WHEN** a file tool, approval preview, API or workspace deployment resolves a path
- **THEN** it checks the resolved destination before accessing it, including existing parents of new files.

#### Scenario: Concurrent writes or interrupted replacement
- **WHEN** AgentHub writes a file
- **THEN** it serializes writes to the resolved path and atomically replaces the complete regular file
- **AND** sandbox quota checks and replacements are serialized per workspace and account for the previous file size.

#### Scenario: A read targets a pipe or oversized file
- **WHEN** AgentHub reads workspace text
- **THEN** it accepts only regular files and bounds the read to the configured limit plus one byte.

### Requirement: Sandbox shell commands SHALL reject recognized path escape patterns

Sandbox enforcement MUST check for path escapes before approval and again before execution.

#### Scenario: A sandbox command matches a Spec 11 escape pattern
- **WHEN** approval is evaluated or the command reaches the execution handler
- **THEN** the command is rejected before prompting or starting a process.
