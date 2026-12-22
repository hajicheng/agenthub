from __future__ import annotations

import json
from collections import Counter
from typing import Any

from app.adapters.multimodal import build_openai_user_content, load_attachments
from app.db.client import db_read, parse_json, row_to_message
from app.observability import trace_step


PUBLIC_CHAT = """m.role IN ('user','agent') AND m.status='complete'
    AND r.parent_run_id IS NULL AND r.delegate_scope IS NULL
    AND COALESCE(r.request_id,'') NOT LIKE 'workflow:%'
    AND NOT EXISTS (SELECT 1 FROM workflow_node_runs n WHERE n.agent_run_id=m.run_id)"""


def estimate_tokens(text: str | list[dict]) -> int:
    if isinstance(text, list):
        return sum(1200 if part.get("type") == "image_url" else estimate_tokens(part.get("text", "")) for part in text)
    if not text:
        return 0
    return max(1, (len(text.encode("utf-8")) + 2) // 3)


def extract_text_from_parts(parts: list[dict[str, Any]]) -> str:
    chunks: list[str] = []
    for p in parts:
        ptype = p.get("type")
        if ptype == "text" and p.get("content"):
            chunks.append(str(p["content"]))
        elif ptype == "code" and p.get("content"):
            lang = p.get("language") or ""
            chunks.append(f"```{lang}\n{p['content']}\n```")
        elif ptype == "artifact_ref" and p.get("artifactId"):
            chunks.append(f"[Artifact: {p['artifactId']}]")
        elif ptype in ("image_attachment", "file_attachment"):
            chunks.append(f"[Attachment {p.get('attachmentId')}: {p.get('fileName')}]")
    return "\n\n".join(chunks).strip()


def build_history_for(
    *,
    conversation_id: str,
    current_agent_id: str,
    current_bot_id: str | None = None,
    exclude_message_id: str | None = None,
    after_created_at: int | None = None,
    after_message_id: str | None = None,
    max_tokens: int = 24000,
    supports_vision: bool = False,
    max_history_images: int = 4,
    max_history_image_turns: int = 3,
    isolated: bool = False,
    exclude_run_id: str | None = None,
    inherited_run_id: str | None = None,
    inherited_context: list[dict] | None = None,
    native_chat: bool = False,
    is_bot_group: bool = False,
) -> list[dict[str, Any]]:
    with db_read() as conn:
        if isolated:
            rows = conn.execute("""WITH RECURSIVE chain(id,depth) AS (
                SELECT parent_queue_run_id,1 FROM agent_runs WHERE id=?
                UNION ALL SELECT r.parent_queue_run_id,c.depth+1 FROM chain c JOIN agent_runs r ON r.id=c.id
                WHERE r.conversation_id=? AND r.agent_id=? AND c.depth<100)
                SELECT m.*,r.override_prompt FROM chain c JOIN agent_runs r ON r.id=c.id
                LEFT JOIN messages m ON m.run_id=r.id WHERE r.conversation_id=? AND r.agent_id=?
                ORDER BY c.depth DESC,m.created_at,m.rowid""",
                (exclude_run_id, conversation_id, current_agent_id, conversation_id, current_agent_id)).fetchall()
        else:
            rows = conn.execute(
                """SELECT m.* FROM messages m LEFT JOIN agent_runs r ON r.id = m.run_id
                WHERE m.conversation_id = ? AND r.parent_run_id IS NULL AND r.delegate_scope IS NULL
                  AND (? IS NULL OR m.run_id IS NULL OR m.run_id != ?)
                  AND (? IS NULL OR (m.created_at,m.rowid) > (
                       SELECT created_at,rowid FROM messages WHERE id=? AND conversation_id=?))
                ORDER BY m.created_at ASC, m.rowid ASC""",
                (conversation_id, exclude_run_id, exclude_run_id, after_message_id, after_message_id, conversation_id),
            ).fetchall()
        agent_rows = conn.execute("SELECT id, name FROM agents").fetchall()
    counts = Counter(r["name"] for r in agent_rows)
    agent_names = {
        r["id"]: r["name"] if counts[r["name"]] == 1 else f"{r['name']} ({r['id']})"
        for r in agent_rows
    }

    messages = [] if isolated else [row_to_message(r) for r in rows]
    chat_msgs: list[dict[str, Any]] = []
    if isolated:
        previous = None
        for row in rows:
            if row["override_prompt"] and (not row["run_id"] or row["run_id"] != previous):
                chat_msgs.append({"role": "user", "content": row["override_prompt"]})
            previous = row["run_id"]
            if row["id"] and row["status"] != "streaming":
                text = extract_text_from_parts(row_to_message(row)["parts"])
                if text:
                    chat_msgs.append({"role": "assistant", "content": text})
    image_turns = []
    inserted_inheritance = False
    for m in messages:
        if exclude_message_id and m["id"] == exclude_message_id:
            continue
        if not after_message_id and after_created_at is not None and m["createdAt"] <= after_created_at:
            continue
        if native_chat and m["status"] != "complete":
            continue
        if m["status"] == "streaming":
            continue
        if not native_chat and inherited_run_id and m["runId"] == inherited_run_id:
            if not inserted_inheritance:
                chat_msgs.extend(inherited_context or [])
                inserted_inheritance = True
            continue
        text = extract_text_from_parts(m["parts"])
        same_speaker = m["agentId"] == current_agent_id and (
            m.get("botId") == current_bot_id or (not is_bot_group and current_bot_id is not None and m.get("botId") is None)
        )
        if m["role"] == "agent" and same_speaker and m["status"] in ("aborted", "error"):
            completed = {part.get("callId") for part in m["parts"] if part.get("type") == "tool_result"}
            pending = [
                {"id": part.get("callId"), "type": "function",
                 "function": {"name": part["toolName"], "arguments": json.dumps(part.get("args") or {}, ensure_ascii=False)}}
                for part in m["parts"] if part.get("type") == "tool_use" and part.get("callId") not in completed
            ]
            if pending:
                chat_msgs.append({"role": "assistant", "content": text or None, "tool_calls": pending})
                continue
        if not text:
            continue
        if m["role"] == "user":
            chat_msgs.append({"role": "user", "content": text})
            if supports_vision and (ids := [p["attachmentId"] for p in m["parts"] if p["type"] == "image_attachment"]):
                image_turns.append((chat_msgs[-1], ids))
        elif m["role"] == "agent":
            if same_speaker:
                chat_msgs.append({"role": "assistant", "content": text})
            else:
                name = m.get("botName") or agent_names.get(m["agentId"] or "", m["agentId"] or "Agent")
                chat_msgs.append({"role": "user", "content": f"[{name}]: {text}"})
                if native_chat:
                    chat_msgs[-1]["peerMessageId"] = m["id"]

        if native_chat and m["role"] in ("user", "agent"):
            chat_msgs[-1]["messageId"] = m["id"]
            if m["role"] == "user":
                chat_msgs[-1]["attachmentCost"] = sum(
                    8192 if part["type"] == "image_attachment" else 4096
                    for part in m["parts"] if part.get("type") in ("image_attachment", "file_attachment")
                )

    if native_chat:
        # The native handoff selector needs every eligible ID, including omitted items.
        return chat_msgs
    max_history_image_turns = min(max_history_image_turns, 3)
    remaining = min(max_history_images, 4)
    for message, ids in reversed(image_turns):
        if remaining <= 0 or max_history_image_turns <= 0:
            break
        items = load_attachments(conversation_id, ids[:remaining])
        content = build_openai_user_content(message["content"], items, supports_vision=True)
        message["content"] = content
        if isinstance(content, list):
            remaining -= len(content) - 1
        max_history_image_turns -= 1

    # Trim from oldest to stay within token budget
    if max_tokens <= 0:
        return []
    total = 0
    kept: list[dict[str, Any]] = []
    for item in reversed(chat_msgs):
        t = estimate_tokens(item.get("content") or "") + len(str(item.get("tool_calls") or "")) // 3
        if total + t > max_tokens:
            break
        kept.append(item)
        total += t
    kept.reverse()
    return kept


def build_resumed_tool_context(conversation_id: str, current_agent_id: str, run_id: str,
                               max_tokens: int = 24000) -> tuple[str | None, list[dict]]:
    from copy import deepcopy
    from app.runner.guardrails import sanitize_messages_for_provider

    with db_read() as conn:
        source = conn.execute(
            """SELECT * FROM agent_runs WHERE conversation_id = ? AND parent_run_id IS NULL
               AND rowid < (SELECT rowid FROM agent_runs WHERE id = ?)
               AND json_extract(bot_member_json, '$.id') IS
                   (SELECT json_extract(bot_member_json, '$.id') FROM agent_runs WHERE id = ?)
               ORDER BY started_at DESC, rowid DESC LIMIT 1""", (conversation_id, run_id, run_id),
        ).fetchone()
        if not source or source["agent_id"] != current_agent_id or source["state"] not in ("aborted", "paused", "interrupted"):
            return None, []
        if conn.execute("SELECT 1 FROM conversation_context_summaries WHERE conversation_id = ? AND created_at >= ?",
                        (conversation_id, source["started_at"])).fetchone():
            return None, []
        trigger = conn.execute("SELECT parts FROM messages WHERE id = ?", (source["trigger_message_id"],)).fetchone()
        rows = conn.execute("SELECT parts FROM messages WHERE run_id = ? ORDER BY created_at, rowid", (source["id"],)).fetchall()
        steps = conn.execute("SELECT * FROM run_steps WHERE run_id = ? AND kind = 'tool_exec'", (source["id"],)).fetchall()
        call_ids = {step["tool_call_id"] for step in steps}
    checkpoint = parse_json(source["checkpoint_json"], {})
    original = checkpoint.get("messages", [])
    boundary = checkpoint.get("historyLength")
    if boundary is None:
        prompt = extract_text_from_parts(parse_json(trigger[0], [])) if trigger else source["override_prompt"]
        boundary = next((pos + 1 for pos in range(len(original) - 1, -1, -1)
                         if original[pos].get("role") == "user" and original[pos].get("content") == prompt), 0)
    original = original[boundary:]
    for row in rows:
        call_ids.update(part.get("callId") for part in parse_json(row[0], []) if part.get("type") == "tool_use")
    start = next((pos for pos, message in enumerate(original) if any(
        call.get("id") in call_ids for call in message.get("tool_calls", [])
    )), None)
    if start is None:
        return None, []
    inherited = deepcopy(original[start:])
    completed = {step["tool_call_id"]: parse_json(step["result_json"], {}) for step in steps if step["status"] == "complete"}
    combined = []
    for position, message in enumerate(inherited):
        combined.append(message)
        calls = message.get("tool_calls") or []
        end = next((i for i in range(position + 1, len(inherited)) if inherited[i].get("role") != "tool"), len(inherited))
        present = {item.get("tool_call_id") for item in inherited[position + 1:end]}
        for call in calls:
            if call["id"] in completed and call["id"] not in present:
                result = completed[call["id"]]
                combined.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(
                    result.get("value") if result.get("value") is not None else {"error": result.get("error")}, ensure_ascii=False,
                )})
    inherited = combined
    if checkpoint.get("model") is not None and rows:
        partial = extract_text_from_parts(parse_json(rows[-1][0], []))
        if partial:
            inherited.append({"role": "assistant", "content": partial})
    repaired = 0
    def repair_notice() -> None:
        nonlocal repaired
        repaired += 1
    inherited = sanitize_messages_for_provider(inherited, repair_notice)
    if repaired:
        from app.runner.run_queue import publish
        publish(conversation_id, "run.guardrail", runId=run_id, kind="dangling_repaired",
                detail="Provider tool-call pairing was repaired")
    truncated = 0
    for message in inherited:
        content = message.get("content")
        if message.get("role") == "tool" and isinstance(content, str) and len(content) > 4000:
            message["content"] = content[:1900] + "\n[历史结果已截断，需要时可重新查询]\n" + content[-1900:]
            truncated += 1
    # Keep complete tool-call groups together when discarding oldest context.
    while len(inherited) > 1 and estimate_tokens(json.dumps(inherited, ensure_ascii=False)) > max_tokens:
        boundary = next((i for i in range(1, len(inherited)) if inherited[i].get("role") != "tool"), len(inherited))
        inherited = inherited[boundary:]
    calls = sum(len(message.get("tool_calls", [])) for message in inherited)
    if not calls:
        return None, []
    with trace_step("context.inherit_tools", conversation_id=conversation_id,
                    metadata={"run_id": run_id, "source_run_id": source["id"], "source_state": source["state"],
                              "source_trace_id": (parse_json(source["trace_context_json"], {}).get("context") or {}).get("trace_id"),
                              "inherited_tool_calls": calls,
                              "inherited_tool_results": sum(m["role"] == "tool" for m in inherited),
                              "repaired_dangling_count": repaired, "truncated_results_count": truncated,
                              "estimated_tokens": estimate_tokens(json.dumps(inherited, ensure_ascii=False))}) as observation:
        if repaired or truncated:
            observation.level = "WARNING"
        observation.input = [call.get("function", {}).get("name") for m in inherited for call in m.get("tool_calls", [])]
    return source["id"], inherited


def get_pinned_messages_block(conversation_id: str) -> str:
    with db_read() as conn:
        conv_row = conn.execute(
            "SELECT pinned_message_ids FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        if not conv_row:
            return ""
        import json
        pinned_ids = json.loads(conv_row["pinned_message_ids"] or "[]")
        if not pinned_ids:
            return ""
        placeholders = ",".join("?" for _ in pinned_ids)
        rows = conn.execute(
            f"""SELECT m.*,a.name FROM messages m LEFT JOIN agent_runs r ON r.id = m.run_id
            LEFT JOIN agents a ON a.id=m.agent_id
            WHERE m.conversation_id=? AND m.id IN ({placeholders}) AND {PUBLIC_CHAT}
            ORDER BY m.created_at,m.rowid""",
            (conversation_id, *pinned_ids),
        ).fetchall()
    if not rows:
        return ""
    lines = ["<pinned_messages>"]
    for r in rows:
        m = row_to_message(r)
        text = extract_text_from_parts(m["parts"])
        if text:
            speaker = "user" if m["role"] == "user" else f"agent {r['name']} ({m['agentId']})"
            lines.append(f"- [{speaker} {m['id']}] {text}")
    lines.append("</pinned_messages>")
    return "\n".join(lines) if len(lines) > 2 else ""
