# Proposal

> Detailed runtime and policy reference lives in `docs/architecture/18-runtime-guardrails-and-hitl.md`.

## Why

AgentHub currently combines several runtime ceilings:
- `CustomAgentAdapter` (`MAX_TURNS = 8`) and `ClaudeCodeAdapter` (`MAX_TURNS = 10`) rely on fixed turn caps without unproductive-loop detection or mid-run token budgets.
- Interrupted runs have no dangling `tool_call` / orphan `tool_result` sanitizer before provider serialization.
- Users cannot steer an active run mid-execution or queue follow-up messages—they must wait or abort the whole run.
- Approvals (`fs_write`, `bash`, `delegate_task`) are fragmented and held only in process memory (`pending_stores.py`), and active runs live only in in-memory `asyncio.Task` objects, so any restart drops pending approvals and running work.
- Existing Langfuse observability (`backend/app/observability.py`) assumes an unbroken in-process span tree and fixed `status/error_type` metadata; without extending it, Auto-LLM review calls would become untracked spend, long approval waits would distort run latency, guardrail interventions would be invisible, and resumed runs after signal wakeups or restarts would split into disconnected traces.

Combining Deer-Flow's L3 safety guardrails & unified three-mode HITL approvals with Pi's steering/follow-up queues, durable checkpoint/sleep/signal recovery, and phase-linked Langfuse tracing turns AgentHub into a resilient, controllable, and fully observable local runtime.

## What Changes

- Add L3 **loop detection** (result-aware sliding-window fingerprinting, deferred soft warnings, and `loop_capped` soft-landing hard stops) and raise the fixed turn ceilings.
- Add L3 **dangling `tool_call` and orphan `tool_result` repair** before provider requests.
- Add root-scoped **token budget** enforcement (covering delegated child runs) with soft wrap-up notices and `budget_capped` soft landings.
- Add **Steering (mid-run redirection) and Follow-up message queues** with idempotent `requestId` admission, safe injection between tool batches, abort-to-draft recovery, and pause-on-failure semantics.
- Unify mutating tool approvals under a single **HITL approval gateway** (`ask` / `auto` via tool-free Auto-LLM risk review with fail-closed fallback / `full`), supporting argument editing and revocable per-conversation exact-operation grants.
- Add **SQLite-backed durable execution**: per-step checkpoints (`run_steps` + `checkpoint_json`), `Sleep / Signal` suspension & wakeup (backing HITL approvals, `ask_user`, timers, and callbacks without holding in-memory futures across restarts), tool `replay_policy` (`safe` vs `unsafe`), and crash-recovery with `restart_limit` loop protection.
- Extend **Langfuse observability** (`observability.py` + `agent_runs.trace_context_json`) with structured guardrail/queue/approval/recovery spans, dedicated `hitl.auto_review` generation cost tracking, phase-sliced spans that survive signal waits and restarts on the same `trace_id`, and strict content redaction and failure isolation.

## Capabilities

### New Capabilities

- `runtime-guardrails` covers loop detection, dangling tool-call repair, per-run token budgets, steering/follow-up input queues, unified HITL approval (`ask` / `auto` / `full`), and SQLite durable step checkpointing with sleep/signal crash recovery.

### Modified Capabilities

- `llm-observability` (structured guardrail/approval/queue/durable spans, `hitl.auto_review` generation accounting, `anthropic_usage`, and persisted `trace_context` phase continuity across suspension and restarts)
- `tools` (add `replay_policy`, unify mutating tool approvals under the HITL gateway)
- `stream-events` (add `tool.approval.pending/resolved`, `run.guardrail`, `run.queue.updated`, and `run.state`)
- `persistence` (add `approval_mode`, `run_token_budget`, run durability & `trace_context_json` columns, `run_steps`, `run_signals`, `run_message_queue`, `tool_approvals`, and `tool_approval_grants`)
- `frontend` (mid-run steering/follow-up composer & queue strip, three-mode approval selector, argument-editing approval card, grant revocation UI, guardrail & resume notices)

## Impact

Affects FastAPI L3 runner/services, `backend/app/observability.py`, L2 adapters (`CustomAgentAdapter` and `ClaudeCodeAdapter`), SQLite bootstrap schema, `StreamEvent` types, and frontend chat/approval UI. Requires security, migration, and recovery-policy sign-off per `CLAUDE.md §6.2` before implementation starts.
