from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from app.db.client import db_read, db_tx, parse_json
from app.observability import trace_step
from app.runner.guardrails import GuardrailsConfig, INTERRUPTED_TOOL, LoopDetector, RunTokenBudget
from app.runner.run_queue import now_ms, persist_queued_message, publish, publish_queue
from app.services.settings_service import get_app_settings
from app.tools.types import ToolResult


class RunSuspended(Exception):
    def __init__(self, state: str = "waiting_signal") -> None:
        super().__init__(state)
        self.state = state


def runtime_config() -> GuardrailsConfig:
    return GuardrailsConfig.model_validate(get_app_settings().get("guardrailsConfig") or {})


class DurableRuntime:
    def __init__(self, run_id: str, conversation_id: str) -> None:
        self.run_id = run_id
        self.conversation_id = conversation_id
        self.config = runtime_config()
        with db_read() as conn:
            run = conn.execute("SELECT * FROM agent_runs WHERE id = ?", (run_id,)).fetchone()
            root = run
            while root and root["parent_run_id"]:
                root = conn.execute("SELECT * FROM agent_runs WHERE id = ?", (root["parent_run_id"],)).fetchone()
            policy = conn.execute(
                "SELECT run_token_budget FROM conversations WHERE id = ?", (conversation_id,),
            ).fetchone()
        self.root_id = root["id"] if root else run_id
        self.checkpoint = parse_json(run["checkpoint_json"], {}) if run else {}
        self.budget_limit = policy["run_token_budget"] if policy and policy["run_token_budget"] is not None else self.config.defaultTokenBudget
        self.loop = LoopDetector(self.config, self.checkpoint.setdefault("loop", []))
        self.stop_reason = self.checkpoint.get("stopReason")

    def _save(self, conn) -> None:
        if self.stop_reason:
            self.checkpoint["stopReason"] = self.stop_reason
        current = conn.execute("SELECT checkpoint_json FROM agent_runs WHERE id = ?", (self.run_id,)).fetchone()
        if current:
            stored = parse_json(current[0], {})
            if "budget" in stored:
                self.checkpoint["budget"] = stored["budget"]
        conn.execute(
            "UPDATE agent_runs SET checkpoint_json = ?, stop_reason = ? WHERE id = ?",
            (json.dumps(self.checkpoint, ensure_ascii=False), self.stop_reason, self.run_id),
        )

    def _notice(self, name: str, reason: str, detail: str, metadata: dict) -> None:
        with trace_step(name, metadata=metadata) as observation:
            observation.level = "WARNING"
        publish(self.conversation_id, "run.guardrail", runId=self.run_id, kind=reason, detail=detail)

    def begin_model(self, turn: int, messages: list[dict], usage: dict, message_id: str, render_steer=None) -> None:
        items, user_messages = [], []
        with db_tx() as conn:
            retry = self.checkpoint.get("model") == turn
            self.refresh_cap()
            if render_steer and not retry and not self.stop_reason:
                limit = -1 if self.config.steeringConsumption == "all" else 1
                items = conn.execute(
                    """SELECT * FROM run_message_queue WHERE run_id = ? AND mode = 'steer' AND status = 'queued'
                       ORDER BY position LIMIT ?""", (self.run_id, limit),
                ).fetchall()
                rendered = []
                for item in items:
                    user_message = persist_queued_message(conn, item)
                    user_messages.append(user_message)
                    content = render_steer(user_message["parts"])
                    rendered.extend(content if isinstance(content, list) else [{"type": "text", "text": content}])
                if rendered:
                    content = rendered[0]["text"] if len(rendered) == 1 and rendered[0]["type"] == "text" else rendered
                    messages.append({"role": "user", "content": content})
            self.checkpoint.update(model=turn, turn=turn, messages=messages, usage=usage, batch=None)
            self.checkpoint.pop("bargeHistory", None)
            conn.execute(
                """INSERT INTO run_steps (run_id, step_id, kind, status, replay_policy, result_json)
                   VALUES (?, ?, 'model_turn', 'running', 'safe', ?)
                   ON CONFLICT (run_id, step_id) DO UPDATE SET result_json = excluded.result_json""",
                (self.run_id, f"model:{turn}", json.dumps({"messageId": message_id})),
            )
            self._save(conn)
        publish(self.conversation_id, "run.state", runId=self.run_id, state="running", phase="model")
        for item, user_message in zip(items, user_messages):
            with trace_step("queue.steer_inject", metadata={
                "queue_item_id": item["id"], "mode": "steer", "consumed_count": len(items),
                "request_id": item["request_id"],
            }, input=item["content"]):
                pass
            publish(self.conversation_id, "message.added", message=user_message)
        if items:
            publish_queue(self.conversation_id, self.run_id)

    def model_done(self, turn: int, messages: list[dict], usage: dict, delta: dict, batch: dict | None,
                   message_id: str, *, terminal: bool, saw_budget_warning: bool) -> bool:
        budget_notice = None
        with db_tx() as conn:
            root = conn.execute("SELECT checkpoint_json FROM agent_runs WHERE id = ?", (self.root_id,)).fetchone()
            if root:
                root_checkpoint = parse_json(root[0], {})
                counters = root_checkpoint.setdefault("budget", {"input": 0, "output": 0, "child": 0, "level": 0})
                if saw_budget_warning:
                    counters["warning_sent"] = True
                budget_notice = RunTokenBudget(counters, self.budget_limit).account(delta, child=self.run_id != self.root_id)
                if budget_notice and budget_notice[0] == "budget_capped":
                    self.stop_reason = self.stop_reason or "budget_capped"
                    root_checkpoint["stopReason"] = root_checkpoint.get("stopReason") or "budget_capped"
                    conn.execute("UPDATE agent_runs SET stop_reason = COALESCE(stop_reason, 'budget_capped') WHERE id = ?", (self.root_id,))
                conn.execute(
                    "UPDATE agent_runs SET checkpoint_json = ? WHERE id = ?",
                    (json.dumps(root_checkpoint, ensure_ascii=False), self.root_id),
                )
            terminal = batch is None and (terminal or bool(self.stop_reason) or not self.has_steer())
            self.checkpoint.update(model=None, turn=turn + 1, messages=messages, usage=usage,
                                   batch=batch, terminal=terminal, lastModelMessage=message_id, loopWarning=False)
            conn.execute(
                """UPDATE run_steps SET status = 'complete' WHERE run_id = ? AND step_id = ?""",
                (self.run_id, f"model:{turn}"),
            )
            conn.execute("UPDATE agent_runs SET restart_count = 0, usage = ? WHERE id = ?", (json.dumps(usage), self.run_id))
            if any(delta.values()):
                conn.execute("UPDATE messages SET usage = ? WHERE id = ?", (json.dumps(delta), message_id))
            self._save(conn)
        if batch:
            publish(self.conversation_id, "run.state", runId=self.run_id, state="running", phase="tool")
        if budget_notice:
            reason, metadata = budget_notice
            if reason == "budget_capped":
                metadata["stop_reason"] = reason
            with trace_step("guardrail.token_budget", metadata=metadata) as observation:
                observation.level = "WARNING"
            publish(self.conversation_id, "run.guardrail", runId=self.root_id, kind=reason,
                    detail="Run token budget reached" if reason == "budget_capped" else "Run used 80% of its token budget")
        return terminal

    def refresh_cap(self) -> str | None:
        with db_read() as conn:
            row = conn.execute("SELECT checkpoint_json FROM agent_runs WHERE id = ?", (self.root_id,)).fetchone()
        budget = parse_json(row[0], {}).get("budget", {}) if row else {}
        if budget.get("level") == 2:
            self.stop_reason = self.stop_reason or "budget_capped"
        return self.stop_reason

    def model_notice(self) -> tuple[str | None, bool]:
        if self.refresh_cap():
            return "A runtime limit has been reached. Give a final summary from existing evidence and call no tools.", False
        notices = []
        if self.checkpoint.get("loopWarning"):
            notices.append("A tool is returning the same result repeatedly. Change approach or finish with the information available.")
        with db_read() as conn:
            row = conn.execute("SELECT checkpoint_json FROM agent_runs WHERE id = ?", (self.root_id,)).fetchone()
        budget = parse_json(row[0], {}).get("budget", {}) if row else {}
        budget_warning = budget.get("level") == 1 and not budget.get("warning_sent")
        if budget_warning:
            notices.append("The run has used at least 80% of its token budget. Wrap up promptly.")
        return "\n".join(notices) or None, budget_warning

    def dangling_repaired(self) -> None:
        publish(self.conversation_id, "run.guardrail", runId=self.run_id, kind="dangling_repaired",
                detail="Provider tool-call pairing was repaired")

    def has_steer(self) -> bool:
        with db_read() as conn:
            return conn.execute(
                "SELECT 1 FROM run_message_queue WHERE run_id = ? AND mode = 'steer' AND status = 'queued'",
                (self.run_id,),
            ).fetchone() is not None

    def tool_info(self, step_id: str):
        with db_read() as conn:
            return conn.execute("SELECT * FROM run_steps WHERE run_id = ? AND step_id = ?", (self.run_id, step_id)).fetchone()

    def start_tool(self, step_id: str, call_id: str, replay_policy: str, *, save_checkpoint: bool = False) -> None:
        with db_tx() as conn:
            conn.execute(
                """INSERT INTO run_steps (run_id, step_id, kind, status, replay_policy, tool_call_id)
                   VALUES (?, ?, 'tool_exec', 'running', ?, ?)
                   ON CONFLICT (run_id, step_id) DO UPDATE SET status = 'running'""",
                (self.run_id, step_id, replay_policy, call_id),
            )
            if save_checkpoint:
                self._save(conn)

    def prepare_tool(self, step_id: str, call_id: str, replay_policy: str) -> None:
        with db_tx() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO run_steps (run_id, step_id, kind, status, replay_policy, tool_call_id)
                   VALUES (?, ?, 'tool_exec', 'pending', ?, ?)""",
                (self.run_id, step_id, replay_policy, call_id),
            )

    def finish_tool(self, step_id: str, call_id: str, policy: str, name: str, args: dict, result: ToolResult, *, observe: bool = True) -> ToolResult:
        value = result.value if result.value is not None else {"error": result.error}
        trigger = self.loop.observe(name, args, value, result.ok) if observe else None
        if trigger:
            action, detail = trigger
            if action == "hard_stop":
                self.stop_reason = "loop_capped"
            else:
                self.checkpoint["loopWarning"] = True
        with db_tx() as conn:
            conn.execute(
                """INSERT INTO run_steps (run_id, step_id, kind, status, replay_policy, tool_call_id, result_json)
                   VALUES (?, ?, 'tool_exec', 'complete', ?, ?, ?) ON CONFLICT (run_id, step_id)
                   DO UPDATE SET status = 'complete', result_json = excluded.result_json""",
                (self.run_id, step_id, policy, call_id, json.dumps(vars(result), ensure_ascii=False)),
            )
            conn.execute("UPDATE agent_runs SET restart_count = 0 WHERE id = ?", (self.run_id,))
            self.refresh_cap()
            self._save(conn)
        if trigger:
            reason = "loop_warn" if action == "warn" else "loop_capped"
            if action == "hard_stop":
                detail["stop_reason"] = reason
            self._notice("guardrail.loop_detect", reason, "Repeated tool call with the same result", {"action": action, **detail})
        return result

    def replay_tool(self, step_id: str, call_id: str, tool_name: str, args: dict, message_id: str) -> ToolResult | None:
        step = self.tool_info(step_id)
        if not step:
            return None
        if step["status"] == "complete":
            return ToolResult(**json.loads(step["result_json"]))
        if step["status"] == "running":
            policy = step["replay_policy"]
            if tool_name == "delegate_task":
                with db_read() as conn:
                    child = conn.execute(
                        "SELECT 1 FROM agent_runs WHERE conversation_id = ? AND request_id IN (?,?)",
                        (self.conversation_id, f"delegate:{self.run_id}:{message_id}",
                         f"delegate:{self.run_id}:{message_id}.{call_id}"),
                    ).fetchone()
                if child:
                    return None
            with trace_step("durable.step_replay", metadata={
                "replay_policy": policy, "replay_action": "rerun" if policy == "safe" else "mark_interrupted",
            }):
                if policy != "safe":
                    return self.finish_tool(step_id, call_id, policy, tool_name, args, ToolResult(False, error=INTERRUPTED_TOOL), observe=False)
        return None

    def close_batch(self, messages: list[dict]) -> None:
        self.checkpoint.update(messages=messages, batch=None)
        with db_tx() as conn:
            self._save(conn)

    def sleep_until(self, wake_at: int) -> None:
        if wake_at <= now_ms():
            return
        with db_tx() as conn:
            conn.execute("UPDATE agent_runs SET state = 'sleeping', wake_at = ? WHERE id = ?", (wake_at, self.run_id))
        with trace_step("durable.suspend", metadata={"run_id": self.run_id, "wake_at": wake_at}):
            publish(self.conversation_id, "run.state", runId=self.run_id, state="sleeping", wakeAt=wake_at)
        raise RunSuspended("sleeping")

    def signal(self, step_id: str, kind: str, request: dict, tool_name: str | None = None, *, expires_at: int | None = None) -> dict:
        key = f"{kind}:{step_id}"
        with db_tx() as conn:
            existing = conn.execute(
                "SELECT * FROM run_signals WHERE run_id = ? AND signal_key = ?", (self.run_id, key),
            ).fetchone()
            if existing and existing["status"] != "pending":
                return parse_json(existing["payload_json"], {"action": "expired"})
            signal_id = existing["id"] if existing else uuid4().hex
            created = now_ms()
            payload = {"id": signal_id, "runId": self.run_id, "conversationId": self.conversation_id, "createdAt": created, **request}
            if not existing:
                conn.execute(
                    """INSERT INTO run_signals (id, run_id, step_id, kind, signal_key, status, payload_json, created_at, expires_at)
                       VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)""",
                    (signal_id, self.run_id, step_id, kind, key, json.dumps(payload, ensure_ascii=False), created, expires_at),
                )
                if tool_name:
                    conn.execute(
                        "INSERT INTO tool_approvals (id, conversation_id, tool_name, request_json) VALUES (?, ?, ?, ?)",
                        (signal_id, self.conversation_id, tool_name, json.dumps(payload, ensure_ascii=False)),
                    )
            if kind == "child_run_settled":
                from app.services.hitl_approval import child_outcome

                if result := child_outcome(request["childRunId"], conn):
                    conn.execute(
                        "UPDATE run_signals SET status = 'delivered', payload_json = ?, delivered_at = ? WHERE id = ?",
                        (json.dumps(result, ensure_ascii=False), created, signal_id),
                    )
                    return result
            conn.execute("UPDATE agent_runs SET state = 'waiting_signal', waiting_signal_key = ? WHERE id = ?", (key, self.run_id))
        with trace_step("durable.suspend", metadata={"signal_kind": kind, "signal_key": key}):
            if not existing:
                if kind == "tool_approval":
                    from app.services.hitl_approval import legacy_pending

                    publish(self.conversation_id, "tool.approval.pending", approval=payload)
                    if legacy := legacy_pending(payload):
                        publish(self.conversation_id, legacy[0], **legacy[1])
                if kind == "ask_user":
                    publish(self.conversation_id, "ask_user.pending", pendingQuestion=payload)
            publish(self.conversation_id, "run.state", runId=self.run_id, state="waiting_signal")
        raise RunSuspended()
