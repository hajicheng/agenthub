# Runtime Guardrails, Steering, Durable Recovery and Unified HITL Approval

## Purpose

Provide a unified L3 runtime control and fault-tolerance foundation for AgentHub—combining loop detection, dangling tool-call repair, per-run token budgets, mid-run steering/follow-up queues, unified three-mode HITL tool approvals (`ask` / `auto` / `full`), SQLite-backed durable checkpoints with `Sleep / Signal` suspension and crash recovery, and full Langfuse observability.

## ADDED Requirements

### Requirement: Runtime SHALL detect and break repetitive tool-call loops

AgentHub MUST persist recent tool name, argument, and outcome fingerprints per run. Repetition MUST prompt a warning before the next model request after tool results, or a tool-free final response and `loop_capped` at the hard limit.

#### Scenario: Agent repeats failing bash command
- **WHEN** a run issues the same failing `bash` command 3 times in the sliding window
- **THEN** AgentHub injects a wrap-up warning before the next model call after all tool results
- **AND** if the identical unproductive call reaches 5 occurrences, AgentHub strips subsequent `tool_calls` and completes the run with `stopReason = "loop_capped"`.

#### Scenario: Agent reads a file whose content changed
- **WHEN** a run reads the same file path after modifying it and receives a different result fingerprint
- **THEN** loop detection MUST NOT count the changed read as a duplicate unproductive call.

### Requirement: Message history SHALL repair dangling tool calls before provider serialization

Before invoking any LLM provider, AgentHub MUST validate tool-call pairing in the outbound message sequence. It MUST insert synthetic error tool results immediately after any `assistant` message with unfulfilled `tool_call_id`s, drop orphan tool results whose originating call is absent, and normalize missing or blank tool-call IDs.

#### Scenario: User aborts mid-tool execution
- **WHEN** a run is aborted after the model emits a `tool_call` and before its `tool_result` is recorded
- **THEN** subsequent model requests on that conversation insert a synthetic interrupted `tool_result` immediately after the dangling `assistant` message
- **AND** the provider does not reject the request with a pairing error.

#### Scenario: Compaction or slicing leaves an orphan tool result
- **WHEN** an outbound message list starts with a `tool` message whose upstream `assistant` call is absent
- **THEN** AgentHub drops the orphan `tool` message before calling the provider.

### Requirement: Runs SHALL enforce configurable cumulative token budgets

When a run token budget is configured, AgentHub MUST accumulate confirmed provider input and output token usage across the root run and its delegated child runs, persisting the counter in the run checkpoint. At the soft warning threshold, AgentHub MUST queue a deferred wrap-up notice; at the hard limit, AgentHub MUST strip further `tool_calls`, stop new delegations, allow a final summary, and record `budget_capped` as the run stop reason.

#### Scenario: Delegated work exhausts the root run budget
- **WHEN** the cumulative token usage of a lead run and its child runs reaches 100% of `runTokenBudget`
- **THEN** AgentHub prevents additional tool calls and child delegations
- **AND** records `stopReason = "budget_capped"` on the root run.

### Requirement: Active runs SHALL support Steering and Follow-up message queues

While a conversation has an active run, AgentHub MUST accept queued user inputs tagged as either `steer` or `follow_up` with optional idempotent `requestId`. Steering messages MUST be injected after the active tool batch finishes and before the next model request without disrupting tool-call pairing. Follow-up messages MUST execute only after the current run finishes cleanly with no remaining tool calls or steering items.

#### Scenario: User steers an agent mid-run
- **WHEN** a user submits a `steer` message while the agent is executing tools
- **THEN** AgentHub lets the active tool batch complete, injects the steering message before the next model request, and continues the run without aborting prior work.

#### Scenario: Run fails with queued follow-up messages
- **WHEN** a run ends with `failed`, `loop_capped`, or `budget_capped` while `follow_up` items remain queued
- **THEN** AgentHub pauses those follow-up items rather than starting them automatically
- **AND** exposes them for explicit user resume or cancellation.

#### Scenario: User aborts an active run with queued inputs
- **WHEN** the user explicitly aborts a run that has unconsumed `steer` or `follow_up` items
- **THEN** AgentHub marks those items `returned` so the frontend restores them into the composer draft.

#### Scenario: Active-run composer adapts by execution phase with Deer-Flow-style menu for tools
- **WHEN** an active run is only thinking or streaming a reply with no executing tool and no pending signal (`phase = "model"`)
- **THEN** the composer hides the queue/steer mode switcher
- **AND** submitting a new message immediately interrupts the in-flight model generation (preserving the partial reply as `aborted`) and starts responding to the new message
- **AND** if a tool begins executing concurrently before the interrupt is processed, the server MUST NOT kill the tool and MUST safely downgrade the submission to a `follow_up` queue item.

#### Scenario: Active-run composer protects executing tools with default queue and Deer-Flow-style switcher
- **WHEN** an active run is executing a tool (`phase = "tool"`) or suspended on `waiting_signal` / `sleeping`
- **THEN** the composer displays a Deer-Flow-style shadcn `DropdownMenu` (never a raw native `<select>`) defaulting to `follow_up` ("排队执行") with an option to switch to `steer` ("调整当前任务"), showing a description and active checkmark for each option.

### Requirement: Mutating tools SHALL pass through a unified HITL approval gateway

AgentHub MUST route mutating tool invocations (`fs_write`, `bash`, and future mutating or untrusted MCP tools) through a single L3 approval gateway governed by `conversation.approvalMode` (`ask`, `auto`, or `full`). Baseline security checks (workspace path containment and platform bash blacklists) MUST remain enforced in all modes.

#### Scenario: User edits arguments before approving in ask mode
- **WHEN** a mutating tool requests approval in `ask` mode and the user submits edited arguments
- **THEN** AgentHub re-validates the edited arguments against workspace and blacklist rules
- **AND** executes the tool with the approved edited arguments.

#### Scenario: User grants exact-operation permission for the conversation
- **WHEN** a user approves an operation with `rememberScope = "exact"`
- **THEN** matching exact operations in the same conversation execute without prompting again
- **AND** revoking that grant immediately restores prompting for subsequent calls.

#### Scenario: Auto-LLM reviewer fails or flags risk
- **WHEN** `conversation.approvalMode` is `auto` and the tool-free reviewer model is unavailable, times out, returns malformed output, or returns medium/high risk
- **THEN** AgentHub MUST fail closed by falling back to an interactive `ask` approval card instead of executing automatically.

#### Scenario: Baseline blacklist triggers in full mode
- **WHEN** `conversation.approvalMode` is `full` and an agent requests a command matching the platform blacklist or a path outside the workspace
- **THEN** AgentHub MUST reject the operation before execution.

#### Scenario: Key Bash command requires approval in every mode
- **WHEN** an agent proposes `pnpm install` in Full or Auto mode
- **THEN** AgentHub requires explicit per-call human approval before executing it
- **AND** a saved grant or a reviewer decision cannot authorize that call.

#### Scenario: Runtime controls use unified shadcn/ui primitives
- **WHEN** users switch approval mode (`ask` / `auto` / `full`), toggle remember-grant or runtime settings, or choose queued send mode in the desktop UI
- **THEN** the UI MUST render AgentHub's `src/components/ui/` shadcn/ui components (`DropdownMenu`, `Button`, `Dialog`, etc.) instead of raw browser-native `<select>` or `<input type="checkbox">` controls.

### Requirement: Runs SHALL persist step checkpoints and support Sleep/Signal crash recovery

AgentHub MUST persist checkpoints before side effects and durable signals or wake times before suspending. Recovery MUST keep waiting runs, preserve guardrail counters, enforce the restart limit, and replay interrupted tools only when declared safe (default `unsafe`). Interrupted running work requires manual resume by default.

#### Scenario: Backend restarts while awaiting HITL approval
- **WHEN** a run transitions to `waiting_signal` for a `tool_approval` and the backend process restarts before the user responds
- **THEN** the pending approval remains visible after restart
- **AND** approving it delivers the signal and resumes the run from its saved checkpoint.

#### Scenario: Backend crashes mid-tool execution
- **WHEN** the process crashes while executing an `unsafe` tool (such as `bash` or `fs_write`)
- **THEN** recovery MUST NOT automatically re-execute the tool
- **AND** MUST record a synthetic `interrupted` tool result so the model or user can decide the next step.

#### Scenario: Backend crashes repeatedly on the same step
- **WHEN** a recovered step crashes and reaches `restart_limit` consecutive restarts without advancing to a new checkpoint
- **THEN** AgentHub terminates the run with `stopReason = "restart_limit"` instead of looping forever.

### Requirement: Guardrails, approvals, queues, and durable recovery SHALL emit isolated Langfuse observations

AgentHub MUST trace guardrail triggers, queue transitions, approvals, reviewer usage, and durable execution when Langfuse is enabled. Resumed phases MUST use the persisted trace context. Preview capture MUST be opt-in and redact credentials, and telemetry errors MUST leave runtime behavior intact.

#### Scenario: Run resumes after approval and backend restart
- **WHEN** a run suspends on `waiting_signal`, the backend restarts, and the user approves the pending tool call
- **THEN** the pre-suspension phase span is already closed rather than spanning the idle wait
- **AND** the resumed `agenthub.run.phase` attaches to the persisted `trace_id` with `resumed = true` under the same `session_id`.

#### Scenario: Auto-LLM reviews a mutating tool call
- **WHEN** `approvalMode = "auto"` evaluates a tool call with the reviewer model
- **THEN** Langfuse records a `hitl.auto_review` generation containing effective model, token usage, `decision`, `risk`, `fallback_to_ask`, and `budget_excluded = true`
- **AND** omits raw prompts and tool arguments unless `LANGFUSE_CAPTURE_CONTENT=true`.
