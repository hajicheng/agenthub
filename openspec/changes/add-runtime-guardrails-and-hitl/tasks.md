# Tasks

> See Spec 18 §12 for the approval boundary, migration, and crash recovery defaults.

## Phase 1: Runtime Guardrails, Steering/Follow-up & Langfuse Helpers (P0)

- [x] 1.1 Upgrade `backend/app/observability.py`: add merged `Observation.extra_metadata` and `Observation.level` (`WARNING`/`ERROR` support), add `anthropic_usage(...)`, and verify `flush_traces()` runs on FastAPI shutdown.
- [x] 1.2 Implement `sanitize_messages_for_provider` (dangling `tool_call` in-place synthetic repair, orphan `tool_result` pruning, malformed ID normalization) with unit tests and trigger-only `guardrail.dangling_repair` Langfuse spans.
- [x] 1.3 Implement `LoopDetector` (sliding window, result-aware fingerprinting, deferred warning injection, hard-stop `tool_calls` stripping, `loop_capped` stop reason), emit `guardrail.loop_detect` Langfuse spans, and replace hardcoded `MAX_TURNS` in both `CustomAgentAdapter` and `ClaudeCodeAdapter` with a configurable safety ceiling.
- [x] 1.4 Implement `RunTokenBudget` (root + child run cumulative accounting, 80% deferred soft warning, 100% soft-landing cap, `budget_capped` stop reason) and emit `guardrail.token_budget` Langfuse spans.
- [x] 1.5 Add `run_message_queue` table, idempotent `requestId` submission, and L3 **Steering / Follow-up** scheduling (inject Steering after tool batch settles; run Follow-up on clean completion; pause Follow-up on failure/cap; return unconsumed items to composer draft on Abort), with `queue.steer_inject` / `queue.paused` / `queue.returned` spans and Follow-up `parent_queue_run_id` metadata linking.
- [x] 1.6 Persist `agent_runs.stop_reason`, emit `run.guardrail` and `run.queue.updated` SSE events, and add frontend guardrail notices plus active-run Steering/Follow-up input & queue strip.

## Phase 2: Unified HITL Approval Gateway, Signal Persistence & Cross-Pause Tracing (P1)

- [x] 2.1 Add SQLite schema changes (`conversations.approval_mode`, `conversations.run_token_budget`, `agent_runs.trace_context_json`, `run_signals`, `tool_approvals`, `tool_approval_grants`) with migration from legacy `fs_write_approval_mode`.
- [x] 2.2 Implement `capture_trace_context()` and `trace_step(..., trace_context=...)` in `backend/app/observability.py` so `agenthub.run.phase` spans close cleanly on suspension and reattach to the same `trace_id` and `session_id` after Signal wakeup or restart.
- [x] 2.3 Implement `HitlApprovalService` in L3 and route `fs_write`, `bash`, and future mutating/MCP tools through it for both `CustomAgentAdapter` and `ClaudeCodeAdapter`; emit `hitl.approval` and `hitl.human_decision` (including `wait_ms`, `args_edited`, and redacted content when enabled) without distorting generation latency.
- [x] 2.4 Migrate pending approvals and `ask_user` from in-memory futures to durable `run_signals` (`waiting_signal` state, early-signal handling, idempotent delivery, restart restoration so approval cards survive backend restarts and wake the run on approval), with `durable.suspend` / `durable.signal_deliver` Langfuse spans.
- [x] 2.5 Add REST endpoints and `tool.approval.pending` / `tool.approval.resolved` / `run.state` SSE events supporting approve, reject with reason, edit-and-approve (re-validated against baseline security), and revocable exact-operation session grants.
- [x] 2.6 Upgrade frontend header approval toggle (`Ask / Auto / Full`), unified approval card (diff + editable args + remember toggle), and per-conversation Tool Permissions revocation list.

## Phase 3: Auto-LLM Reviewer & Full Durable Step Recovery (P2)

- [x] 3.1 Implement tool-free Auto-LLM risk reviewer with strict JSON schema validation, 8s timeout, `fail-closed` fallback to `ask`, and dedicated `hitl.auto_review` Langfuse `generation` observations (capturing model, provider usage, `decision`, `risk`, `fallback_to_ask`, `budget_excluded=True`, and redacted preview under `LANGFUSE_CAPTURE_CONTENT=true`).
- [x] 3.2 Add `replay_policy ('safe' | 'unsafe')` to `ToolDefinition`, persist per-step `run_steps` and `agent_runs.checkpoint_json` (including loop window & token budget state), and implement `Sleep` (`wake_at`) timer scheduling.
- [x] 3.3 Implement startup crash-recovery scanner respecting `replay_policy` (`safe` auto-rerun vs `unsafe` synthetic `interrupted` result) and `restart_limit` crash-loop breaker, emitting `durable.recover` / `durable.step_replay` spans and reopening `agenthub.run.phase` on the persisted `trace_id` with `resumed=True` and `restart_count`.
- [x] 3.4 Expose guardrail thresholds, default token budget, Auto-LLM reviewer model, and crash-resume policy in Settings UI (`app_settings.guardrails_config`).
- [x] 3.5 Add backend pytest coverage (including simulated restart recovery, Langfuse trace continuity, redaction, and telemetry failure isolation tests), `eval/` regression scenarios, and Playwright E2E tests for loop capping, budget soft landing, steering/follow-up, dangling repair, and editable HITL approvals.

## Phase 3.5: Phase-Aware Active-Run Interaction & Design System Alignment

- [x] 3.6 Expose run execution phase (`phase: 'model' | 'tool'`) on `run.state` and add server-arbitrated `mode: 'interrupt'` handling: immediately interrupt pure model streaming (preserving partial output as `aborted`) and respond to the new message, while safely downgrading to `follow_up` queuing if tool execution has started.
- [x] 3.7 Update `MessageInput` to hide the mode switcher during pure model streaming (direct Enter/Send interrupts) and show a Deer-Flow-style shadcn `DropdownMenu` (default `follow_up` "排队执行", switchable to `steer` "调整当前任务", with descriptions and checkmarks) only while tools are executing or suspended.
- [x] 3.8 Replace all raw native `<select>` and `<input type="checkbox">` controls introduced in `MessageInput`, `RuntimeControls` (aligning approval mode menu with Deer-Flow `ToolApprovalMode`), and `SettingsDialog` with AgentHub's `src/components/ui/` shadcn/ui primitives.
- [x] 3.9 Preserve Spec 17 conversational feedback persistence on durable `delegate_task` `revise` and reflect edited HITL approval arguments back into persisted `tool_use` parts and subsequent model context.
