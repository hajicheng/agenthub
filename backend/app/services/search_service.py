from __future__ import annotations

import sqlite3
import time
from typing import Any

from app.db.client import db_read, parse_json
from app.services.agent_output_service import _secrets, redact_sensitive_text
from app.services.conversation_context import PUBLIC_CHAT, extract_text_from_parts


def _maybe_quote(q: str) -> str:
    if q.endswith("*") or "(" in q:
        return q
    if any(char in q for char in "-./:@"):
        escaped = q.replace('"', '""')
        return f'"{escaped}"'
    return q


def search_messages(
    *,
    query: str,
    limit: int = 20,
    offset: int = 0,
    conversation_id: str | None = None,
    role: str | None = None,
    fallback: str | None = None,
) -> dict[str, Any]:
    trimmed = query.strip()
    if not trimmed:
        return {"hits": [], "total": 0, "tookMs": 0}
    limit = min(max(limit, 1), 100)
    offset = max(offset, 0)

    if fallback == "like" or len(trimmed) < 3:
        return _run_like(trimmed, limit, offset, conversation_id, role)
    return _run_fts(trimmed, limit, offset, conversation_id, role)


def _run_fts(
    q: str, limit: int, offset: int, conversation_id: str | None, role: str | None
) -> dict[str, Any]:
    start = int(time.time() * 1000)
    fts_query = _maybe_quote(q)
    sql = """
        SELECT
            m.id AS messageId,
            m.conversation_id AS conversationId,
            m.role AS role,
            m.agent_id AS agentId,
            m.created_at AS createdAt,
            snippet(messages_fts, 0, '<mark>', '</mark>', '…', 12) AS snippetHtml,
            c.title AS conversationTitle,
            a.name AS agentName,
            a.avatar AS agentAvatar
        FROM messages_fts
        JOIN messages m ON m.rowid = messages_fts.rowid
        JOIN conversations c ON c.id = m.conversation_id
        LEFT JOIN agents a ON a.id = m.agent_id
        WHERE messages_fts MATCH ?
          AND (? IS NULL OR m.conversation_id = ?)
          AND (? IS NULL OR m.role = ?)
        ORDER BY bm25(messages_fts)
        LIMIT ? OFFSET ?
    """
    with db_read() as conn:
        try:
            rows = conn.execute(
                sql, (fts_query, conversation_id, conversation_id, role, role, limit, offset)
            ).fetchall()
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if "fts5" in msg or "syntax" in msg or "no such column" in msg:
                return {"hits": [], "total": 0, "tookMs": 0, "error": "INVALID_QUERY"}
            if "no such table" in msg:
                return _run_like(q, limit, offset, conversation_id, role)
            raise

        total = len(rows)
        if len(rows) == limit:
            count_row = conn.execute(
                """SELECT COUNT(*) AS n FROM messages_fts
                   JOIN messages m ON m.rowid = messages_fts.rowid
                   WHERE messages_fts MATCH ?
                     AND (? IS NULL OR m.conversation_id = ?)
                     AND (? IS NULL OR m.role = ?)""",
                (fts_query, conversation_id, conversation_id, role, role),
            ).fetchone()
            total = int(count_row["n"]) if count_row else len(rows)

    hits = [dict(r) for r in rows]
    return {"hits": hits, "total": total, "tookMs": int(time.time() * 1000) - start}


def _run_like(
    q: str, limit: int, offset: int, conversation_id: str | None, role: str | None
) -> dict[str, Any]:
    start = int(time.time() * 1000)
    sql = f"""
        SELECT
            m.id AS messageId,
            m.conversation_id AS conversationId,
            m.role AS role,
            m.agent_id AS agentId,
            m.created_at AS createdAt,
            substr({_TEXT}, max(1, instr(lower({_TEXT}), lower(?)) - 30), 80) AS snippetHtml,
            c.title AS conversationTitle,
            a.name AS agentName,
            a.avatar AS agentAvatar
        FROM messages m
        JOIN conversations c ON c.id = m.conversation_id
        LEFT JOIN agents a ON a.id = m.agent_id
        WHERE instr(lower({_TEXT}), lower(?)) > 0 AND m.status != 'streaming'
          AND (? IS NULL OR m.conversation_id = ?)
          AND (? IS NULL OR m.role = ?)
        ORDER BY m.created_at DESC
        LIMIT ? OFFSET ?
    """
    with db_read() as conn:
        rows = conn.execute(
            sql, (q, q, conversation_id, conversation_id, role, role, limit, offset)
        ).fetchall()
    hits = [dict(r) for r in rows]
    return {"hits": hits, "total": len(hits), "tookMs": int(time.time() * 1000) - start}


# Only public text parts are searchable, including on installations without FTS5.
_TEXT = """(SELECT group_concat(json_extract(value,'$.content'),' ') FROM json_each(m.parts)
            WHERE json_extract(value,'$.type')='text')"""


def search_chat_history(args, ctx):
    words = list(dict.fromkeys(s.strip() for s in args.get("keywords", []) if s.strip()))
    target = args.get("messageId")
    if bool(words) == bool(target):
        raise ValueError("Specify keywords or messageId")
    with db_read() as db:
        caller = db.execute("""SELECT id FROM agent_runs r WHERE r.id=? AND r.conversation_id=?
            AND r.agent_id=? AND r.parent_run_id IS NULL AND r.delegate_scope IS NULL
            AND COALESCE(r.request_id,'') NOT LIKE 'workflow:%'""",
            (ctx.run_id, ctx.conversation_id, ctx.agent_id)).fetchone()
        if not caller:
            raise ValueError("History lookup requires an ordinary chat run")
        secrets = _secrets(db)
        where = ["m.conversation_id=?", PUBLIC_CHAT]
        params = [ctx.conversation_id]
        for name, clause in (("role", "m.role=?"), ("agentId", "m.agent_id=?"),
                             ("since", "m.created_at>=?"), ("until", "m.created_at<=?")):
            if name in args:
                where.append(clause)
                params.append(args[name])
        base = """FROM messages m LEFT JOIN agent_runs r ON r.id=m.run_id
                  LEFT JOIN agents a ON a.id=m.agent_id"""
        fields = "m.id,m.role,m.agent_id,a.name,m.created_at,m.rowid AS position"
        if target:
            predicate = " AND ".join(where)
            anchor = db.execute(f"SELECT {fields},m.parts {base} WHERE {predicate} AND m.id=?",
                                (*params, target)).fetchone()
            if not anchor:
                raise ValueError("Message not found in this chat")

            def neighbors(op, order, limit):
                return db.execute(f"""SELECT {fields},{_TEXT} AS content {base} WHERE {predicate}
                    AND (m.created_at,m.rowid) {op} (?,?) ORDER BY m.created_at {order},m.rowid {order} LIMIT ?""",
                    (*params, anchor["created_at"], anchor["position"], limit)).fetchall()

            rows = [*reversed(neighbors("<", "DESC", args.get("before", 2))), anchor,
                    *neighbors(">", "ASC", args.get("after", 2))]
        else:
            mode = " AND " if args.get("match") == "all" else " OR "
            fts = all(len(s) >= 3 for s in words) and db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='messages_fts'").fetchone()
            rank = ""
            if fts:
                base += " JOIN messages_fts ON messages_fts.rowid=m.rowid"
                where.append("messages_fts MATCH ?")
                params.append(mode.join('"' + s.replace('"', '""') + '"' for s in words))
                if args.get("order") != "newest":
                    rank = "bm25(messages_fts),"
            else:
                where.append("(" + mode.join(f"instr(lower({_TEXT}),lower(?))>0" for _ in words) + ")")
                params.extend(words)
            rows = db.execute(f"""SELECT {fields},{_TEXT} AS content {base}
                WHERE {' AND '.join(where)} ORDER BY {rank}m.created_at DESC,m.rowid DESC LIMIT ? OFFSET ?""",
                (*params, args.get("limit", 5), args.get("offset", 0))).fetchall()

    hits = []
    for row in rows:
        exact = row["id"] == target
        content = extract_text_from_parts(parse_json(row["parts"], [])) if exact else row["content"]
        text = redact_sensitive_text(content or "", secrets)
        folded = text.lower()
        pos = min((index for word in words if (index := folded.find(word.lower())) >= 0), default=0)
        start = args.get("textOffset", 0) if exact else max(0, pos - 100)
        end = start + (1600 if exact else 400)
        hits.append({"messageId": row["id"], "role": row["role"], "agentId": row["agent_id"],
                     "agentName": row["name"], "createdAt": row["created_at"],
                     "snippet": text[start:end], "truncated": start > 0 or end < len(text),
                     "textOffset": start, "nextTextOffset": end if end < len(text) else None})
    return {"hits": hits}
