from __future__ import annotations

from app.db.client import row_to_artifact, row_to_message
from app.runner.run_queue import publish


def _upsert_row(conn, table: str, row: dict, conflict_cols: tuple[str, ...]) -> None:
    columns = list(row)
    non_key = [c for c in columns if c not in conflict_cols]
    cols_sql = ",".join(columns)
    qs_sql = ",".join("?" for _ in columns)
    conflict_sql = ",".join(conflict_cols)
    if non_key:
        update_sql = ",".join(f"{c}=excluded.{c}" for c in non_key)
        sql = f"INSERT INTO {table} ({cols_sql}) VALUES ({qs_sql}) ON CONFLICT({conflict_sql}) DO UPDATE SET {update_sql}"
    else:
        sql = f"INSERT INTO {table} ({cols_sql}) VALUES ({qs_sql}) ON CONFLICT({conflict_sql}) DO NOTHING"
    conn.execute(sql, list(row.values()))


def capture_snapshot(conn, conversation_id: str) -> dict:
    snap = {table: [dict(row) for row in conn.execute(
        f"SELECT * FROM {table} WHERE conversation_id = ? ORDER BY rowid", (conversation_id,),
    )] for table in ("messages", "artifacts", "agent_runs", "tool_approvals", "run_message_queue", "delegated_tasks")}
    snap["run_steps"] = [dict(row) for row in conn.execute(
        """SELECT s.* FROM run_steps s JOIN agent_runs r ON r.id = s.run_id
           WHERE r.conversation_id = ? ORDER BY s.rowid""",
        (conversation_id,),
    )]
    snap["run_signals"] = [dict(row) for row in conn.execute(
        """SELECT s.* FROM run_signals s JOIN agent_runs r ON r.id = s.run_id
           WHERE r.conversation_id = ? ORDER BY s.rowid""",
        (conversation_id,),
    )]
    return snap


def restore_snapshot(conn, conversation_id: str, run_id: str | None, snapshot: dict) -> dict:
    conn.execute("DELETE FROM conversation_context_summaries WHERE conversation_id=?", (conversation_id,))
    conn.execute("DELETE FROM provider_sessions WHERE conversation_id=? AND session_scope_key='conversation'", (conversation_id,))
    removed = {"messages": [], "artifacts": []}
    for table in ("messages", "artifacts"):
        original_ids = {row["id"] for row in snapshot.get(table, ())}
        current_ids = [row[0] for row in conn.execute(f"SELECT id FROM {table} WHERE conversation_id = ?", (conversation_id,))]
        removed[table] = [key for key in current_ids if key not in original_ids]
        conn.executemany(f"DELETE FROM {table} WHERE id = ?", [(key,) for key in removed[table]])
    # Use ON CONFLICT DO UPDATE (never INSERT OR REPLACE) so existing agent_runs do NOT
    # trigger SQLite ON DELETE CASCADE and wipe prior run_steps/run_signals/delegated_tasks.
    table_conflicts = (
        ("agent_runs", ("id",)),
        ("artifacts", ("id",)),
        ("messages", ("id",)),
        ("run_steps", ("run_id", "step_id")),
        ("run_signals", ("id",)),
        ("tool_approvals", ("id",)),
        ("run_message_queue", ("id",)),
        ("delegated_tasks", ("id",)),
    )
    for table, conflict_cols in table_conflicts:
        for row in snapshot.get(table, ()):
            _upsert_row(conn, table, row, conflict_cols)
    if run_id:
        conn.execute("UPDATE agent_runs SET rollback_snapshot_json = NULL, checkpoint_json = NULL WHERE id = ?", (run_id,))
    return {"removed": removed, "messages": [row_to_message(row) for row in snapshot.get("messages", ())],
            "artifacts": [row_to_artifact(row) for row in snapshot.get("artifacts", ())]}


def publish_restored(conversation_id: str, restored: dict) -> None:
    publish(conversation_id, "message.removed", messageIds=restored["removed"]["messages"],
            artifactIds=restored["removed"]["artifacts"])
    for artifact in restored["artifacts"]:
        publish(conversation_id, "artifact.create", artifact=artifact)
    for message in restored["messages"]:
        publish(conversation_id, "message.added", message=message)
