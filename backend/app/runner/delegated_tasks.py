import json
from contextlib import nullcontext
from pathlib import Path
from sqlite3 import Connection, Row

from app.db.client import db_read, db_tx
from app.runner.run_queue import insert_queue_item, now_ms, publish_queue
from app.services.agent_output_service import READ_OUTPUT_MAX_BYTES, byte_size, extract_run_summary, worktree_metadata
from app.services.worktree_service import task_path, worktrees
from app.tools.command_scope import command_scopes
from app.tools.types import ToolContext

NEXT = "Completion will wake this run. Do not poll task_status."


def running_result(child_id: str, db: Connection | None = None) -> dict:
    with nullcontext(db) if db is not None else db_read() as conn:
        task = conn.execute("SELECT id FROM delegated_tasks WHERE child_run_id=?", (child_id,)).fetchone()
        return {"taskId": task["id"], "childRunId": child_id, "status": "running", "next": NEXT,
                **worktree_metadata(conn, child_id)}


def _owner(db: Connection, task: Row, ctx: ToolContext) -> bool:
    if task["conversation_id"] != ctx.conversation_id:
        return False
    run_id = ctx.run_id
    while run_id:
        run = db.execute("SELECT agent_id,parent_queue_run_id FROM agent_runs WHERE id=? AND conversation_id=?",
                         (run_id, ctx.conversation_id)).fetchone()
        if not run or run["agent_id"] != ctx.agent_id:
            return False
        if run_id == task["parent_run_id"]:
            return True
        run_id = run["parent_queue_run_id"]
    return False


def _wake_content(db: Connection, item_id: str) -> tuple[str, int]:
    ids = [row[0] for row in db.execute("""SELECT id FROM delegated_tasks
        WHERE wake_item_id=? AND delivery_status='queued' ORDER BY created_at,rowid""", (item_id,))]
    return (f"Delegated task(s) {', '.join(ids)} finished. Call task_status or read_agent_output "
            "to inspect their results.", len(ids))


def latest_run(db: Connection, run_id: str) -> Row:
    row = db.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone()
    while successor := db.execute("""SELECT * FROM agent_runs WHERE parent_queue_run_id=?
            AND conversation_id=? AND agent_id=? ORDER BY rowid DESC LIMIT 1""",
            (row["id"], row["conversation_id"], row["agent_id"])).fetchone():
        row = successor
    return row


def settle_task(db: Connection, child_id: str, state: str, worktree_result: dict | None = None) -> tuple[str, int] | None:
    if worktree_result is not None:
        db.execute("UPDATE delegated_tasks SET worktree_result_json=? WHERE child_run_id=?",
                   (json.dumps(worktree_result, ensure_ascii=False), child_id))
    task = db.execute("SELECT * FROM delegated_tasks WHERE child_run_id=? AND status='running'",
                      (child_id,)).fetchone()
    if not task:
        return None
    info = extract_run_summary(child_id, db)
    status = {"complete": "complete", "aborted": "cancelled"}.get(state, "failed")
    db.execute("UPDATE delegated_tasks SET status=?,result_summary=?,finished_at=? WHERE id=?",
               (status, info["summary"][:4000], now_ms(), task["id"]))
    if task["mode"] == "sync" or task["delivery_status"] != "pending":
        return None
    parent = latest_run(db, task["parent_run_id"])["id"]
    owner = db.execute("SELECT state FROM agent_runs WHERE id=?", (parent,)).fetchone()
    if not owner or owner[0] in ("aborted", "failed", "stopping"):
        db.execute("UPDATE delegated_tasks SET delivery_status='disposed' WHERE id=?", (task["id"],))
        return None
    item = db.execute("""SELECT id FROM run_message_queue WHERE run_id=? AND mode='queue' AND request_id IS NULL
                         AND status IN ('queued','paused')""", (parent,)).fetchone()
    if not item:
        item = insert_queue_item(db, task["conversation_id"], parent, "queue", "", [], None)
    db.execute("UPDATE delegated_tasks SET delivery_status='queued',wake_item_id=? WHERE id=?",
               (item["id"], task["id"]))
    content, count = _wake_content(db, item["id"])
    db.execute("UPDATE run_message_queue SET content=? WHERE id=?", (content, item["id"]))
    return parent, count


def _mark(db: Connection, task: Row, delivery: str) -> str | None:
    db.execute("UPDATE delegated_tasks SET delivery_status=? WHERE id=?", (delivery, task["id"]))
    if task["wake_item_id"]:
        content, count = _wake_content(db, task["wake_item_id"])
        changed = db.execute("""UPDATE run_message_queue SET content=?,
            status=CASE WHEN ?=0 THEN 'cancelled' ELSE status END
            WHERE id=? AND status IN ('queued','paused') RETURNING run_id""",
            (content, count, task["wake_item_id"])).fetchone()
        if changed:
            return changed["run_id"]
    return None


def acknowledge_summary(info: dict, ctx: ToolContext) -> None:
    if any(info.get(k) for k in ("textTruncated", "structuredOutputTruncated", "artifactsTruncated")):
        return
    with db_tx() as db:
        task = db.execute("""SELECT * FROM delegated_tasks WHERE child_run_id=? AND status!='running'
                             AND delivery_status IN ('pending','queued')""", (info["runId"],)).fetchone()
        if not task or not _owner(db, task, ctx):
            return
        owner = _mark(db, task, "acknowledged")
    if owner:
        publish_queue(ctx.conversation_id, owner)


def child_result(child_id: str, db: Connection | None = None) -> dict:
    info = extract_run_summary(child_id, db)
    result = {"summary": info["summary"][:4000], "error": info["error"], "status": info["state"],
              "artifactIds": [a["id"] for a in info["artifacts"]]}
    if "worktree" in info:
        result["worktree"] = info["worktree"]
    if len(info["summary"]) > 4000:
        result["textTruncated"] = True
    # Leave room for the taskId and childRunId added by the caller.
    while byte_size(result) > READ_OUTPUT_MAX_BYTES - 1000:
        if result["artifactIds"]:
            result["artifactIds"] = result["artifactIds"][:len(result["artifactIds"]) // 2]
            result["artifactIdsTruncated"] = True
        else:
            result["summary"] = result["summary"][:len(result["summary"]) // 2]
            result["textTruncated"] = True
    return result


def _dispose_tree(db: Connection, task: Row) -> tuple[set[str], set[str]]:
    tasks = db.execute("""WITH RECURSIVE tree(id) AS (
        SELECT ? UNION SELECT d.id FROM tree JOIN delegated_tasks p ON p.id=tree.id
        JOIN delegated_tasks d ON d.parent_run_id=p.child_run_id WHERE d.conversation_id=?
    ) SELECT * FROM delegated_tasks WHERE id IN (SELECT id FROM tree)""",
        (task["id"], task["conversation_id"])).fetchall()
    owners, active = set(), set()
    for entry in tasks:
        if entry["status"] == "running":
            active.add(entry["child_run_id"])
            db.execute("UPDATE delegated_tasks SET status='cancelled',finished_at=? WHERE id=?",
                       (now_ms(), entry["id"]))
        if owner := _mark(db, entry, "disposed"):
            owners.add(owner)
    # AgentRunner.stop recursively aborts active children. Restart at gaps left by completed parents.
    roots = {entry["child_run_id"] for entry in tasks
             if entry["child_run_id"] in active and entry["parent_run_id"] not in active}
    return owners, roots


def task_status(args: dict, ctx: ToolContext, *, cancel: bool = False) -> dict:
    owners, roots = set(), set()
    with db_tx() as db:
        task = db.execute("SELECT * FROM delegated_tasks WHERE id=?", (args["taskId"],)).fetchone()
        if not task or not _owner(db, task, ctx):
            raise ValueError("Task not found for this parent run")
        child = task["child_run_id"]
        if ctx.observation and task["wake_item_id"]:
            count = db.execute("SELECT COUNT(*) FROM delegated_tasks WHERE wake_item_id=?",
                               (task["wake_item_id"],)).fetchone()[0]
            ctx.observation.extra_metadata["coalesced_task_count"] = count
        running = task["status"] == "running"
        if running and not cancel:
            return running_result(child, db)
        result = {"taskId": task["id"], "childRunId": child}
        if not running:
            result.update(child_result(child, db), status=task["status"])
        if cancel:
            owners, roots = _dispose_tree(db, task)
            if running:
                result["status"] = "cancelled"
        elif task["delivery_status"] not in ("disposed", "acknowledged"):
            if owner := _mark(db, task, "acknowledged"):
                owners.add(owner)
    if roots:
        from app.runner.agent_runner import agent_runner
        for run_id in roots:
            from app.runner.delegated_question_reactor import DelegatedQuestionReactor
            DelegatedQuestionReactor.withdraw(ctx.conversation_id, run=run_id)
            agent_runner.abort(run_id)
    for owner in owners:
        publish_queue(ctx.conversation_id, owner)
    return result


_cleaning: set[str] = set()


def check_checkout_available(path: str | None) -> None:
    if path and (path in _cleaning or not Path(path).is_dir()):
        raise ValueError("Worktree is being cleaned or has already been removed")


async def cleanup_task(args: dict, ctx: ToolContext) -> dict:
    with db_read() as db:
        task = db.execute("SELECT * FROM delegated_tasks WHERE id=?", (args["taskId"],)).fetchone()
        if not task or not _owner(db, task, ctx):
            raise ValueError("Task not found for this parent run")
        path = task_path(ctx.conversation_id, task["root_task_id"] or task["id"])
        if task["isolation"] != "worktree" or str(path) != task["worktree_path"]:
            raise ValueError("Task has no managed checkout")
        if task["status"] == "running" or not json.loads(task["worktree_result_json"] or "{}").get("commit"):
            raise ValueError("Wait for successful worktree collection before cleanup")
        runs = db.execute("""SELECT r.id,r.state FROM agent_runs r
                             WHERE r.conversation_id=? AND r.worktree_path=?""",
                          (ctx.conversation_id, str(path))).fetchall()
        for run in runs:
            scope = command_scopes.scopes.get(run["id"])
            if run["state"] not in ("complete", "failed", "aborted") or (scope and (scope.processes or scope.external_processes)):
                raise ValueError("A run still uses this checkout")
        if db.execute("""SELECT 1 FROM background_tasks b JOIN agent_runs r ON r.id=b.source_run_id
                         WHERE r.worktree_path=? AND b.status IN ('running','input_required')""", (str(path),)).fetchone():
            raise ValueError("Background tasks still use this checkout")
    key = str(path)
    if key in _cleaning:
        raise ValueError("Cleanup already in progress")
    _cleaning.add(key)
    try:
        await worktrees.cleanup_path(key)
    finally:
        _cleaning.discard(key)
    return {"taskId": task["id"], "branch": task["worktree_branch"], "cleaned": True}
