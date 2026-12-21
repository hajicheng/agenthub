from __future__ import annotations

from app.db.client import row_to_artifact, row_to_message
from app.runner.run_queue import publish


def capture_snapshot(conn, conversation_id: str) -> dict:
    return {table: [dict(row) for row in conn.execute(
        f"SELECT * FROM {table} WHERE conversation_id = ? ORDER BY rowid", (conversation_id,),
    )] for table in ("messages", "artifacts", "agent_runs")}


def restore_snapshot(conn, conversation_id: str, run_id: str, snapshot: dict) -> dict:
    conn.execute("DELETE FROM conversation_context_summaries WHERE conversation_id=?", (conversation_id,))
    conn.execute("DELETE FROM provider_sessions WHERE conversation_id=? AND session_scope_key='conversation'", (conversation_id,))
    removed = {"messages": [], "artifacts": []}
    for table in ("messages", "artifacts"):
        original_ids = {row["id"] for row in snapshot[table]}
        current_ids = [row[0] for row in conn.execute(f"SELECT id FROM {table} WHERE conversation_id = ?", (conversation_id,))]
        removed[table] = [key for key in current_ids if key not in original_ids]
        conn.executemany(f"DELETE FROM {table} WHERE id = ?", [(key,) for key in removed[table]])
    for table in ("agent_runs", "artifacts", "messages"):
        for row in snapshot[table]:
            columns = list(row)
            conn.execute(f"INSERT OR REPLACE INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                         list(row.values()))
    conn.execute("UPDATE agent_runs SET rollback_snapshot_json = NULL, checkpoint_json = NULL WHERE id = ?", (run_id,))
    return {"removed": removed, "messages": [row_to_message(row) for row in snapshot["messages"]],
            "artifacts": [row_to_artifact(row) for row in snapshot["artifacts"]]}


def publish_restored(conversation_id: str, restored: dict) -> None:
    publish(conversation_id, "message.removed", messageIds=restored["removed"]["messages"],
            artifactIds=restored["removed"]["artifacts"])
    for artifact in restored["artifacts"]:
        publish(conversation_id, "artifact.create", artifact=artifact)
    for message in restored["messages"]:
        publish(conversation_id, "message.added", message=message)
