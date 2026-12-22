# Design

> Detailed numbered spec: `docs/architecture/18-runtime-guardrails-and-hitl.md`.

## Context

- Both `backend/app/adapters/custom_adapter.py` (`MAX_TURNS = 8`) and `backend/app/adapters/claude_code_adapter.py` (`MAX_TURNS = 10`, pure-Python Anthropic SDK) drive their own tool loops and invoke `tool_registry.execute(...)` directly.
- `backend/app/runner/agent_runner.py` tracks active runs only in `_active_runs` / `_tasks`, and `backend/app/services/pending_stores.py` keeps pending writes, bash commands, questions, and dispatch plans only in process memory.
- `backend/app/observability.py` exports OpenTelemetry spans to Langfuse using `trace_step(...)`, propagating `session_id=conversation_id`, redacting content behind `LANGFUSE_CAPTURE_CONTENT=true`, and isolating telemetry failures from runtime control flow. Currently, `Observation` only updates `status` / `error_type` and assumes an unbroken in-process asyncio context.
- AgentHub's architecture requires business policy, approval state, queues, telemetry helpers, and DB writes to stay in L3/L1 rather than leaking into L2 adapters or L5 UI.

## Goals

- Unify safety guardrails, mid-run steering/follow-up queues, HITL approvals, durable SQLite checkpoints, and Langfuse observability inside one cohesive L3 runtime pipeline shared by both `CustomAgentAdapter` and `ClaudeCodeAdapter`.
- Prefer graceful degradation ("soft landing" by stripping unexecuted `tool_calls`) over hard exceptions when loop or token budget limits trigger.
- Guarantee that steering messages and delayed warnings never break `assistant(tool_calls) -> tool_result` provider pairing.
- Persist waiting states (`tool_approval`, `ask_user`, timers) via `Sleep / Signal` so restarts do not lose pending approval cards or strand runs.
- Prevent duplicate side effects and crash loops on restart using explicit tool `replay_policy` (`safe` vs `unsafe`) and bounded `restart_limit`.
- Keep Langfuse traces accurate and unbroken across pauses and restarts: never leave open spans across multi-hour human waits, track `Auto-LLM` review calls as billed `generation` observations, and preserve strict redaction and telemetry-failure isolation.

## Decisions

- **Unified checkpointed state**: Loop-detection sliding windows and cumulative token budgets are stored in `agent_runs.checkpoint_json` so crash recovery never resets safety budgets.
- **Phase-sliced Langfuse tracing with persisted `trace_context_json`**: When a run starts, capture its Langfuse/OTel `trace_id` into `agent_runs.trace_context_json`. Close the active `agenthub.run.phase` span when entering `waiting_signal` or `sleeping`, and reopen a new phase span under the same `trace_id` and `session_id` upon Signal wakeup or crash recovery (`resumed=True, phase_index=N, restart_count=K`). This keeps the full run on one Langfuse trace without inflating compute duration with human wait time.
- **Separate billing for auxiliary LLM calls**: `hitl.auto_review` is traced as `as_type="generation"` with full `model` and normalized `usage` (`openai_usage` / `anthropic_usage`) and tagged `budget_excluded=True` so Langfuse spend totals stay complete while run token budgets remain predictable.
- **Signal-only guardrail spans**: Emit `guardrail.loop_detect` and `guardrail.dangling_repair` spans only when a warning, hard stop, or repair actually occurs, avoiding per-turn span noise on healthy runs.
- **Follow-up trace boundaries**: Steering messages stay inside the active run's trace (`queue.steer_inject` span); Follow-up items start a fresh trace in the same Langfuse `session_id` linked via `metadata.parent_queue_run_id` so long multi-turn queues do not create unbounded single traces.
- **Deferred warning & steering injection**: Warnings and queued Steering messages are injected right before the next model request (after all `tool` result messages settle), preserving strict provider pairing.
- **Pause follow-ups after failure**: When a run terminates as `failed`, `loop_capped`, `budget_capped`, or `interrupted`, pending Follow-up queue entries pause instead of executing blindly; explicit user Abort returns unconsumed entries to the composer draft.
- **Signal-backed HITL & `ask_user`**: Pending approvals and questions register durable `run_signals` rows and transition the run to `waiting_signal`, releasing in-memory coroutines. Signal delivery (idempotent by `(run_id, signal_key)`, supporting early signals and optional `expires_at`) wakes the runner from its latest checkpoint.
- **Conservative tool replay default**: `ToolDefinition.replay_policy` defaults to `'unsafe'`. Only explicitly annotated read-only/idempotent tools (`'safe'`) auto-rerun after a mid-tool crash; `'unsafe'` tools emit a synthetic `interrupted` tool result on recovery.
- **In-place dangling repair**: Synthetic error `tool` messages are inserted immediately after dangling `assistant` messages rather than appended to the tail, and orphan `tool` messages without an upstream call are dropped before provider calls.
- **Migration safety**: Map legacy `fs_write_approval_mode = 'review'` to `'ask'` and legacy `'auto'` to `'full'` so existing behavior does not silently shift when LLM-reviewed `'auto'` launches.
- **Explicit approval for key shell commands**: Keep the existing per-call human approval requirement in every mode. Exact grants apply to ordinary allowed commands.
- **Recovery and review defaults**: Suspend pending signals until delivery, mark other interrupted work for manual resume by default, and require an explicit reviewer model configuration for automatic review.
- **Phase-aware active-run input & Deer-Flow shadcn/ui consistency**: Active-run submission adapts to whether a tool side effect is in flight. When the run is only thinking or streaming a text reply (`phase = "model"`, no executing tool or pending signal), hide any mode switcher and let direct send immediately interrupt (barge-in) the streaming reply—preserving the partial output as `aborted`—and start answering the new message; the server atomically verifies the run phase and safely downgrades to `follow_up` queuing if tool execution started concurrently so running tools are never accidentally killed. Only while tools are actively executing or suspended (`waiting_signal` / `sleeping`) does the composer show a Deer-Flow-style shadcn `DropdownMenu` (defaulting to `follow_up` / "排队执行", switchable to `steer` / "调整当前任务", each item with title, muted helper text, and checkmark). All selectors and toggles across `MessageInput`, `RuntimeControls` (including Deer-Flow-style `ToolApprovalMode` menu), and `SettingsDialog` MUST use `src/components/ui/` shadcn/ui primitives instead of raw native `<select>` or `<input type="checkbox">` controls.

## Risks and Trade-offs

- **Scope vs incremental delivery**: Full durable step replay is significantly heavier than middleware guardrails and steering queues. Mitigation: stage delivery across 3 clean phases—Phase 1 (guardrails + steering/follow-up + `observability.py` metadata/level upgrade), Phase 2 (unified HITL + Signal-backed approval persistence + cross-suspension `trace_context` continuity), Phase 3 (Auto-LLM reviewer with generation tracing + full `run_steps` crash-recovery & `Sleep` scheduler).
- **Auto-LLM latency and cost**: Mitigate by skipping safe read-only tools, honoring exact-operation session grants, enforcing an 8s review timeout, and using a lightweight tool-free model profile; Langfuse `hitl.auto_review` traces expose actual cost, latency, and fail-closed fallback rates for tuning.
- **Langfuse SDK context propagation**: Verify how the pinned Langfuse Python SDK version attaches explicit `trace_context` (`trace_id` / `parent_span_id`) without breaking `propagate_attributes(session_id=...)` and ensure graceful fallback if trace context propagation fails.
- **Adapter parity**: Both `CustomAgentAdapter` and `ClaudeCodeAdapter` run AgentHub-controlled Python tool loops and share the full Phase 1–3 pipeline; future external CLI/SDK adapters (such as a re-enabled Codex adapter) integrate with whatever hooks those runtimes expose.
