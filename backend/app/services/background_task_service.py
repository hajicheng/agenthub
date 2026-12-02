from __future__ import annotations

import asyncio
import contextvars
import json
from typing import Protocol
from uuid import uuid4

from app.db.client import db_read, db_tx, parse_json
from app.observability import capture_trace_context, trace_step
from app.runner.run_queue import now_ms, publish
from app.tools.command_scope import CommandProcess, command_scopes, read_log


class BackgroundTaskDriver(Protocol):
    async def submit(self, arguments: dict) -> dict: ...
    async def poll_status(self, task: dict) -> dict: ...
    async def cancel(self, task: dict) -> bool: ...


def task_record(row) -> dict:
    return {"id": row["id"], "conversationId": row["conversation_id"],
            "sourceRunId": row["source_run_id"], "sourceCallId": row["source_call_id"],
            "kind": row["kind"], "title": row["title"], "commandOrTool": row["command_or_tool"],
            "status": row["status"], "result": parse_json(row["result_json"], None), "error": row["error"],
            "cancelRequestedAt": row["cancel_requested_at"], "createdAt": row["created_at"],
            "updatedAt": row["updated_at"], "finishedAt": row["finished_at"]}


class BackgroundTaskService:
    def __init__(self) -> None:
        self.commands: dict[str, CommandProcess] = {}
        self.watchers: dict[str, asyncio.Task] = {}
        self.drivers: dict[str, BackgroundTaskDriver] = {}

    def list(self, conversation_id: str, *, active_only: bool = False) -> list[dict]:
        with db_read() as conn:
            return [task_record(row) for row in conn.execute(
                """SELECT * FROM background_tasks WHERE conversation_id = ?
                   AND (? = 0 OR status IN ('running', 'input_required'))
                   ORDER BY created_at DESC, rowid DESC LIMIT 100""", (conversation_id, active_only),
            )]

    def get(self, conversation_id: str, task_id: str):
        with db_read() as conn:
            row = conn.execute("SELECT * FROM background_tasks WHERE id = ? AND conversation_id = ?",
                               (task_id, conversation_id)).fetchone()
        if not row:
            raise LookupError("Background task not found in this conversation")
        return row

    def publish(self, task_id: str) -> None:
        with db_read() as conn:
            row = conn.execute("SELECT * FROM background_tasks WHERE id = ?", (task_id,)).fetchone()
        if row:
            publish(row["conversation_id"], "background_task.updated", task=task_record(row))

    def handoff(self, conversation_id: str, run_id: str, call_id: str) -> dict:
        scope = command_scopes.scopes.get(run_id)
        command = scope.processes.get(call_id) if scope else None
        if not command or command.ctx.conversation_id != conversation_id:
            raise LookupError("Running Bash call not found in this conversation")
        if command.background_task_id:
            return task_record(self.get(conversation_id, command.background_task_id))
        if scope.cancelled.is_set() or command.returncode() is not None:
            raise ValueError("Command is already stopping or finished")
        with db_read() as conn:
            run = conn.execute("SELECT trace_context_json FROM agent_runs WHERE id = ? AND conversation_id = ?",
                               (run_id, conversation_id)).fetchone()
        context = parse_json(run[0], {}).get("context") if run else capture_trace_context()
        task_id, now = uuid4().hex, now_ms()
        with trace_step("background_task.handoff", conversation_id=conversation_id, trace_context=context,
                        metadata={"task_id": task_id, "kind": "bash", "source_run_id": run_id,
                                  "source_call_id": call_id, "elapsed_before_handoff_ms": command.elapsed_ms}):
            with db_tx() as conn:
                conn.execute(
                    """INSERT INTO background_tasks (id, conversation_id, source_run_id, source_call_id, kind,
                       title, command_or_tool, status, log_path, trace_context_json, created_at, updated_at)
                       VALUES (?, ?, ?, ?, 'bash', ?, ?, 'running', ?, ?, ?, ?)""",
                    (task_id, conversation_id, run_id, call_id, command.command[:80], command.command,
                     str(command.path), json.dumps(context), now, now),
                )
            command.background_task_id = task_id
            self.commands[task_id] = command
            command.transferred.set()
            self._watch(task_id, self._watch_command(task_id, command, context))
            self.publish(task_id)
        return task_record(self.get(conversation_id, task_id))

    def _watch(self, task_id: str, coroutine) -> None:
        task = contextvars.Context().run(asyncio.create_task, coroutine)
        self.watchers[task_id] = task
        task.add_done_callback(lambda _: self.watchers.pop(task_id, None))

    async def _watch_command(self, task_id: str, command: CommandProcess, context: dict | None) -> None:
        with trace_step("background_task.run", as_type="tool", conversation_id=command.ctx.conversation_id,
                        trace_context=context, input={"command": command.command},
                        metadata={"task_id": task_id, "kind": "bash", "source_run_id": command.ctx.run_id,
                                  "source_call_id": command.call_id}) as observation:
            try:
                result = await asyncio.shield(command.task)
                cancelled = command.cancelled.is_set()
                status = "cancelled" if cancelled else "completed" if result.ok else "failed"
                observation.status = "cancelled" if cancelled else "complete" if result.ok else "failed"
                observation.extra_metadata.update(command.metadata())
                observation.output = result.value
                self._finish(task_id, status, result.value, result.error)
            except Exception as exc:
                observation.fail(exc)
                self._finish(task_id, "failed", error=f"Background command failed: {type(exc).__name__}")
            finally:
                self.commands.pop(task_id, None)

    def _finish(self, task_id: str, status: str, result=None, error: str | None = None) -> None:
        with db_tx() as conn:
            conn.execute(
                "UPDATE background_tasks SET status = ?, result_json = ?, error = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                (status, json.dumps(result, ensure_ascii=False), error, now_ms(), now_ms(), task_id),
            )
        self.publish(task_id)

    def log(self, conversation_id: str, task_id: str) -> dict:
        row = self.get(conversation_id, task_id)
        if not row["source_call_id"]:
            raise LookupError("Task has no local log")
        return read_log(row["source_call_id"])

    async def cancel(self, conversation_id: str, task_id: str, *, trigger: str = "ui_drawer") -> dict:
        row = self.get(conversation_id, task_id)
        context = parse_json(row["trace_context_json"], None)
        with trace_step("background_task.cancel", conversation_id=conversation_id, trace_context=context,
                        metadata={"task_id": task_id, "kind": row["kind"], "source_run_id": row["source_run_id"],
                                  "source_call_id": row["source_call_id"], "trigger": trigger,
                                  "cancel_retry_count": 0, "killed_process_tree": False}) as observation:
            if row["status"] not in ("running", "input_required"):
                return task_record(row)
            with db_tx() as conn:
                conn.execute("UPDATE background_tasks SET cancel_requested_at = COALESCE(cancel_requested_at, ?), updated_at = ? WHERE id = ?",
                             (now_ms(), now_ms(), task_id))
            if command := self.commands.get(task_id):
                command.cancelled.set()
                await asyncio.shield(command.task)
                if watcher := self.watchers.get(task_id):
                    await asyncio.shield(watcher)
                observation.extra_metadata.update(command.metadata())
            elif row["kind"] == "mcp" and (driver := self.drivers.get(row["command_or_tool"])):
                for retry in range(3):
                    observation.extra_metadata["cancel_retry_count"] = retry
                    if await driver.cancel(task_record(row)):
                        self._finish(task_id, "cancelled")
                        break
            else:
                self._finish(task_id, "cancelled")
            observation.status = "cancelled"
        return task_record(self.get(conversation_id, task_id))

    def recover(self) -> None:
        with db_read() as conn:
            rows = conn.execute("SELECT * FROM background_tasks WHERE status IN ('running', 'input_required')").fetchall()
        for row in rows:
            with trace_step("background_task.recover", conversation_id=row["conversation_id"],
                            trace_context=parse_json(row["trace_context_json"], None),
                            metadata={"task_id": row["id"], "kind": row["kind"], "source_run_id": row["source_run_id"]}) as observation:
                if row["kind"] == "mcp" and row["command_or_tool"] in self.drivers:
                    self._watch(row["id"], self._poll(task_record(row)))
                else:
                    observation.status, observation.level = "failed", "WARNING"
                    self._finish(row["id"], "failed", error="服务重启，本地后台命令已中断")

    async def _poll(self, task: dict) -> None:
        driver = self.drivers[task["commandOrTool"]]
        while self.get(task["conversationId"], task["id"])["status"] in ("running", "input_required"):
            result = await driver.poll_status(task)
            if result.get("status") in ("completed", "failed", "cancelled"):
                self._finish(task["id"], result["status"], result.get("result"), result.get("error"))
                return
            await asyncio.sleep(1)

    async def shutdown(self) -> None:
        await asyncio.gather(*(self.cancel(command.ctx.conversation_id, task_id, trigger="shutdown")
                               for task_id, command in list(self.commands.items())), return_exceptions=True)
        for task in list(self.watchers.values()):
            task.cancel()
        await asyncio.gather(*list(self.watchers.values()), return_exceptions=True)


background_task_service = BackgroundTaskService()
