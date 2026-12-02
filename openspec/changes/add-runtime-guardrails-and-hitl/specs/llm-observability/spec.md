# LLM Observability (Delta)

## Purpose

Extend AgentHub's Langfuse observability contract (`llm-observability`) to cover runtime guardrails, mid-run steering/follow-up queues, unified HITL approvals (including Auto-LLM review generations), and cross-suspension / cross-restart durable trace continuity.

## ADDED Requirements

### Requirement: Guardrail interventions SHALL emit warning-level structured spans

When loop detection, dangling tool-call repair, or token budget thresholds trigger, AgentHub MUST emit a dedicated span (`guardrail.loop_detect`, `guardrail.dangling_repair`, or `guardrail.token_budget`) with `level="WARNING"` and structured counts/stop reasons without emitting per-turn spans when no intervention occurs.

#### Scenario: Loop hard stop triggers
- **WHEN** loop detection strips unexecuted `tool_calls` at the hard limit
- **THEN** Langfuse records a `guardrail.loop_detect` span with `action = "hard_stop"`, tool name, hashed fingerprint, and repeat count
- **AND** records `stop_reason = "loop_capped"` on the enclosing run phase.

### Requirement: Unified HITL approvals and Auto-LLM reviews SHALL be traced separately from tool execution and model turns

AgentHub MUST record HITL gate outcomes (`hitl.approval`) and human wait/decision durations (`hitl.human_decision`) outside provider `generation` spans. Every Auto-LLM risk evaluation MUST be recorded as a `generation` observation (`hitl.auto_review`) with normalized provider token usage (`openai_usage` or `anthropic_usage`), risk/decision metadata, and `budget_excluded = true`.

#### Scenario: Auto-LLM times out and falls back to ask
- **WHEN** an Auto-LLM review call exceeds the 8-second timeout
- **THEN** `hitl.auto_review` finishes with `timed_out = true`, `fallback_to_ask = true`, and `level = "WARNING"`
- **AND** `hitl.approval` reflects escalation to human review.

### Requirement: Durable phase spans SHALL preserve trace continuity across suspension and restarts

AgentHub MUST persist the run's trace context in `agent_runs.trace_context_json`, close the active `agenthub.run.phase` span when entering `waiting_signal` or `sleeping`, and attach resumed or crash-recovered phases to the same `trace_id` and `session_id` with `phase_index`, `resumed`, and `restart_count` metadata. Follow-up queue runs MUST start a new trace in the same `session_id` linked via `parent_queue_run_id`.

#### Scenario: Langfuse is unreachable during crash recovery
- **WHEN** the recovery scanner resumes a suspended run while Langfuse export is failing
- **THEN** the run resumes normally from SQLite without blocking or raising telemetry errors.
