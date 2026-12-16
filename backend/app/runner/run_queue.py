from __future__ import annotations

import json
import sqlite3
import time
from typing import Any
from uuid import uuid4

from app.db.client import db_read, db_tx, row_to_message
from app.ids import new_message_id
from app.observability import trace_step
from app.services.event_bus import event_bus


def now_ms() -> int:
    return int(time.time() * 1000)


def publish(conversation_id: str, event_type: str, **fields: Any) -> None:
    event_bus.publish({"type": event_type, "conversationId": conversation_id, "timestamp": now_ms(), **fields})


def queue_item(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"], "conversationId": row["conversation_id"], "runId": row["run_id"],
        "mode": row["mode"], "content": row["content"], "attachmentIds": json.loads(row["attachments_json"]),
        "requestId": row["request_id"], "status": row["status"], "createdAt": row["created_at"],
    }


def list_queue(conversation_id: str, run_id: str | None = None) -> list[dict]:
    with db_read() as conn:
        return [queue_item(row) for row in conn.execute(
            """SELECT * FROM run_message_queue WHERE conversation_id = ?
               AND (? IS NULL OR run_id = ?) AND status IN ('queued', 'paused', 'returned')
               ORDER BY position, rowid""", (conversation_id, run_id, run_id),
        )]


def publish_queue(conversation_id: str, run_id: str) -> None:
    publish(conversation_id, "run.queue.updated", runId=run_id, items=list_queue(conversation_id))


def insert_queue_item(conn: sqlite3.Connection, conversation_id: str, run_id: str, mode: str,
                      content: str, attachment_ids: list[str], request_id: str | None) -> dict:
    item_id = uuid4().hex
    conn.execute(
        """INSERT INTO run_message_queue (id, conversation_id, run_id, mode, content, attachments_json,
           request_id, status, created_at, position) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?,
           (SELECT COALESCE(MAX(position), 0) + 1 FROM run_message_queue WHERE conversation_id = ?))""",
        (item_id, conversation_id, run_id, mode, content, json.dumps(attachment_ids), request_id, now_ms(), conversation_id),
    )
    return queue_item(conn.execute("SELECT * FROM run_message_queue WHERE id = ?", (item_id,)).fetchone())


def patch_queue(conversation_id: str, run_id: str, item_id: str, *, content: str | None, action: str | None, before_id: str | None = None) -> None:
    with db_tx() as conn:
        row = conn.execute(
            """SELECT * FROM run_message_queue WHERE conversation_id = ? AND run_id = ? AND id = ?
               AND status IN ('queued', 'paused', 'returned')""", (conversation_id, run_id, item_id),
        ).fetchone()
        if not row:
            raise LookupError("Queue item not found")
        if content is not None and row["agent_delivery_json"] and content != row["content"]:
            raise ValueError("Agent messages cannot be edited after approval")
        status = {"cancel": "cancelled", "return": "returned"}.get(action, row["status"])
        conn.execute(
            "UPDATE run_message_queue SET content = COALESCE(?, content), status = ? WHERE id = ?",
            (content, status, item_id),
        )
        if action in ("up", "down"):
            comparison, order = ("<", "DESC") if action == "up" else (">", "ASC")
            neighbor = conn.execute(
                f"""SELECT id, position FROM run_message_queue WHERE run_id = ? AND status = ?
                    AND position {comparison} ? ORDER BY position {order} LIMIT 1""",
                (run_id, row["status"], row["position"]),
            ).fetchone()
            if neighbor:
                conn.executemany("UPDATE run_message_queue SET position = ? WHERE id = ?", [
                    (neighbor["position"], item_id), (row["position"], neighbor["id"]),
                ])
        if before_id and before_id != item_id:
            queued = conn.execute(
                "SELECT id, position FROM run_message_queue WHERE run_id = ? AND status = 'queued' ORDER BY position",
                (run_id,),
            ).fetchall()
            ordered = [item["id"] for item in queued]
            if item_id not in ordered or before_id not in ordered:
                raise LookupError("Reordering requires two queued items in the same run")
            ordered.remove(item_id)
            ordered.insert(ordered.index(before_id), item_id)
            conn.executemany("UPDATE run_message_queue SET position = ? WHERE id = ?",
                             [(item["position"], next_id) for item, next_id in zip(queued, ordered)])
    publish_queue(conversation_id, run_id)


def resolve_input_attachments(conn: sqlite3.Connection, conversation_id: str, ids: list[str]) -> list[sqlite3.Row]:
    if not ids:
        return []
    rows = conn.execute(
        f"""SELECT * FROM attachments WHERE conversation_id = ?
            AND id IN ({','.join('?' for _ in ids)})""", (conversation_id, *ids),
    )
    by_id = {row["id"]: row for row in rows}
    return [by_id[attachment_id] for attachment_id in ids if attachment_id in by_id]


def persist_queued_message(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    attachments = resolve_input_attachments(conn, row["conversation_id"], json.loads(row["attachments_json"]))
    message = persist_run_input(conn, row["conversation_id"], row["content"], attachments,
                                role="system" if row["mode"] == "queue" or row["agent_delivery_json"] else "user")
    conn.execute("UPDATE run_message_queue SET status = 'consumed' WHERE id = ?", (row["id"],))
    return message


def persist_run_input(conn: sqlite3.Connection, conversation_id: str, content: str, attachments: list[sqlite3.Row],
                      *, role: str = "user") -> dict:
    parts = [{"type": "text", "content": content}] if content else []
    for attachment in attachments:
        parts.append({
            "type": "image_attachment" if attachment["kind"] == "image" else "file_attachment",
            "attachmentId": attachment["id"], "fileName": attachment["file_name"],
            "mimeType": attachment["mime_type"], "size": attachment["size"],
        })
    mid = new_message_id()
    now = now_ms()
    conn.execute(
        """INSERT INTO messages (id, conversation_id, role, parts, status, created_at)
           VALUES (?, ?, ?, ?, 'complete', ?)""",
        (mid, conversation_id, role, json.dumps(parts, ensure_ascii=False), now),
    )
    conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conversation_id))
    return row_to_message(conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone())


def settle_queue(conn: sqlite3.Connection, run_id: str, status: str, reason: str) -> str | None:
    stranded_steering = conn.execute(
        "SELECT 1 FROM run_message_queue WHERE run_id = ? AND mode = 'steer' AND status = 'queued'", (run_id,),
    ).fetchone()
    queue_status = "returned" if status == "aborted" else (
        "paused" if reason != "complete" or stranded_steering else None
    )
    if queue_status:
        changed = conn.execute(
            "UPDATE run_message_queue SET status = ? WHERE run_id = ? AND status IN ('queued', 'paused')",
            (queue_status, run_id),
        ).rowcount
        if changed:
            return queue_status
    return None


def note_queue_transition(conversation_id: str, run_id: str, status: str) -> None:
    with trace_step(f"queue.{status}", metadata={"run_id": run_id, "status": status}):
        pass
    publish_queue(conversation_id, run_id)
