from __future__ import annotations

import asyncio
import json
import os
import re
from collections import Counter
from contextlib import contextmanager, nullcontext
from sqlite3 import Connection, Row
from threading import Lock

from app.db.client import db_read, parse_json, stored_trace_secrets
from app.observability import redact_diagnostic
from app.services.worktree_service import patch
from app.services.event_bus import event_bus
from app.tools.types import ToolContext

DEFAULT_MAX_CHARS_PER_ITEM = 500
READ_OUTPUT_MAX_BYTES = 30_000
MIN_ENV_SECRET_LENGTH = 12
TERMINAL = {"complete", "failed", "aborted", "interrupted"}
NOTE = ("One or more items were truncated. Call read_agent_output with messageId and "
        "textOffset=nextTextOffset to read the remaining text.")
_TOKEN = re.compile(r"(?i)\b(?:bearer\s+|sk-)[\w.~+/=-]+")
_KEY = re.compile(r"(?i)(?:api[_-]?key|token|password|secret|authorization|cookie|private[_-]?key)$")
_ASSIGNMENT = re.compile(r"(?i)(?<![\w-])[\w-]*(?:api[_-]?key|token|password|secret|authorization|cookie)[\"']?\s*[:=]\s*(?:\"(?:\\.|[^\"\\])*\"|'[^']*'|[^\s,;}]+)")


def byte_size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _page_bytes(page: dict) -> int:
    # A null cursor on the final page can be larger than a short ID.
    return byte_size(page) + max(0, byte_size(None) - byte_size(page.get("nextCursor")))


_mcp_tokens: set[str] = set()
_token_lock = Lock()


@contextmanager
def protect_mcp_token(token: str):
    with _token_lock:
        _mcp_tokens.add(token)
    try:
        yield
    finally:
        with _token_lock:
            _mcp_tokens.discard(token)


def _secrets(db: Connection | None = None) -> tuple[str, ...]:
    values = {v for v in stored_trace_secrets(db, min_env_length=MIN_ENV_SECRET_LENGTH) if len(v) >= 5}
    values.update(v for k, v in os.environ.items()
                  if len(v) >= MIN_ENV_SECRET_LENGTH and (_KEY.search(k) or k.upper().endswith("_KEY")))
    with _token_lock:
        values.update(_mcp_tokens)
    return tuple(sorted(values, key=len, reverse=True))


def redact_sensitive_text(text: str, secrets: tuple[str, ...] | None = None) -> str:
    text = redact_diagnostic(text, _secrets() if secrets is None else secrets)
    text = _TOKEN.sub("[REDACTED]", text)
    return _ASSIGNMENT.sub("[REDACTED]", text).replace("[redacted]", "[REDACTED]")


def _redact(value, secrets: tuple[str, ...]):
    if isinstance(value, dict):
        return {redact_sensitive_text(k, secrets): "[REDACTED]" if _KEY.search(k) else _redact(v, secrets)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v, secrets) for v in value]
    return redact_sensitive_text(value, secrets) if isinstance(value, str) else value


def _check_access(db: Connection, caller: str, conversation: str) -> None:
    if not db.execute("SELECT 1 FROM conversations WHERE id=?", (conversation,)).fetchone():
        raise ValueError("Conversation not found")
    if caller != conversation and db.execute(
        "SELECT 1 FROM app_settings WHERE id='singleton' AND allow_cross_conversation_read=0"
    ).fetchone():
        raise ValueError("Cross-conversation reads disabled")


def _run(db: Connection, run_id: str, caller: str | None = None, conversation: str | None = None) -> Row:
    row = db.execute("""SELECT id,conversation_id,agent_id,state,error,structured_output_json
                        FROM agent_runs WHERE id=?""", (run_id,)).fetchone()
    if not row or (conversation is not None and row["conversation_id"] != conversation):
        raise ValueError("Run not found in conversation")
    _check_access(db, caller if caller is not None else row["conversation_id"], row["conversation_id"])
    return row


def _parts(row: Row) -> list[dict]:
    return [p for p in parse_json(row["parts"], []) if isinstance(p, dict)]


def worktree_metadata(db: Connection, run_id: str, secrets: tuple[str, ...] | None = None) -> dict:
    task = db.execute("""SELECT worktree_path,worktree_branch,worktree_base_commit,worktree_result_json
                         FROM delegated_tasks WHERE child_run_id=? AND isolation='worktree'""", (run_id,)).fetchone()
    if not task:
        return {}
    data = parse_json(task["worktree_result_json"], {})
    data.pop("diff", None)
    data.pop("repo", None)
    data.update(path=task["worktree_path"], branch=task["worktree_branch"], baseCommit=task["worktree_base_commit"])
    if "changedFiles" in data:
        _trim_metadata(data, "changedFiles", 5000)
        data["diffStat"] = data["diffStat"][:1500]
    return {"worktree": _redact(data, secrets if secrets is not None else _secrets(db))}


def _summary(db: Connection, row: Row, secrets: tuple[str, ...], *, structured: bool = True) -> dict:
    text = report = ""
    mid = report_id = None
    ids = {}
    for message in db.execute(
        """SELECT id,parts FROM messages WHERE conversation_id=? AND run_id=? AND role='agent'
           ORDER BY created_at,rowid""", (row["conversation_id"], row["id"]),
    ):
        parts = _parts(message)
        content = "\n".join(p["content"] for p in parts if p.get("type") == "text" and p.get("content"))
        if content.strip():
            text, mid = content, message["id"]
        for p in parts:
            if p.get("type") == "artifact_ref" and isinstance(p.get("artifactId"), str):
                ids[p["artifactId"]] = None
            if p.get("toolName") == "report_task_result" and isinstance(p.get("args"), dict):
                if summary := p["args"].get("summary"):
                    report, report_id = str(summary), message["id"]
    artifacts = []
    for aid in ids:
        artifact = db.execute("SELECT id,title,type,version FROM artifacts WHERE id=? AND conversation_id=?",
                              (aid, row["conversation_id"])).fetchone()
        if artifact:
            artifacts.append({**dict(artifact), "title": redact_sensitive_text(artifact["title"], secrets)[:500]})
    state = row["state"]
    if state in TERMINAL - {"complete"}:
        text = (row["error"] or f"Agent run {state}.") + ("\n" + text if text else "")
    elif not text and state == "complete":
        if report:
            text, mid = report, report_id
        elif artifacts:
            text = f"Run completed and produced {len(artifacts)} artifact(s): " + ", ".join(a["title"] for a in artifacts)
        else:
            text = "Agent run completed without text output."
    result = {"runId": row["id"], "agentId": row["agent_id"], "state": state,
              "messageId": mid or row["id"], "summary": redact_sensitive_text(text, secrets),
              "error": redact_sensitive_text(row["error"], secrets)[:2000] if row["error"] else None,
              "artifacts": artifacts}
    result.update(worktree_metadata(db, row["id"], secrets))
    if structured and row["structured_output_json"] is not None:
        result["structuredOutput"] = _redact(json.loads(row["structured_output_json"]), secrets)
    return result


def extract_run_summary(run_id: str, db: Connection | None = None) -> dict:
    with nullcontext(db) if db is not None else db_read() as conn:
        return _summary(conn, _run(conn, run_id), _secrets(conn))


def _trim_metadata(result: dict, key: str, budget: int = 15_000) -> None:
    items = result[key]
    if byte_size(items) > budget:
        used = 2
        for i, item in enumerate(items):
            used += byte_size(item) + 2
            if used > budget:
                result[key] = items[:i]
                result[key + "Truncated"] = True
                break


def list_runs(args: dict, ctx: ToolContext) -> dict:
    conversation = args.get("conversationId", ctx.conversation_id)
    where, params = ["r.conversation_id=?"], [conversation]
    for name, column in (("agentId", "agent_id"), ("parentRunId", "parent_run_id")):
        if name in args:
            where.append(f"r.{column}=?")
            params.append(args[name])
    if states := args.get("states"):
        where.append(f"r.state IN ({','.join('?' for _ in states)})")
        params.extend(states)
    result = {"conversationId": conversation, "runs": [], "nextCursor": None}
    with db_read() as db:
        _check_access(db, ctx.conversation_id, conversation)
        secrets = _secrets(db)
        if cursor := args.get("cursor"):
            where.append("(r.started_at,r.rowid) < (SELECT started_at,rowid FROM agent_runs WHERE id=? AND conversation_id=?)")
            params.extend((cursor, conversation))
        limit = args.get("limit", 10)
        rows = db.execute(f"""SELECT r.id,r.conversation_id,r.agent_id,r.parent_run_id,r.state,r.error,
            r.started_at,r.finished_at,r.structured_output_json IS NOT NULL AS has_output,a.name
            FROM agent_runs r JOIN agents a ON a.id=r.agent_id
            WHERE {' AND '.join(where)} ORDER BY r.started_at DESC,r.rowid DESC LIMIT ?""", (*params, limit + 1))
        for row in rows:
            if len(result["runs"]) == limit:
                break
            info = _summary(db, row, secrets, structured=False)
            entry = {"runId": row["id"], "agentId": row["agent_id"], "parentRunId": row["parent_run_id"],
                     "agentName": redact_sensitive_text(row["name"], secrets)[:200], "state": row["state"],
                     "startedAt": row["started_at"], "finishedAt": row["finished_at"], "error": info["error"],
                     "preview": " ".join(info["summary"].split())[:200],
                     "artifactIds": [a["id"] for a in info["artifacts"]],
                     "hasStructuredOutput": bool(row["has_output"])}
            if "worktree" in info:
                entry["worktree"] = info["worktree"]
            _trim_metadata(entry, "artifactIds", 10000)
            result["runs"].append(entry)
            result["nextCursor"] = row["id"]
            if _page_bytes(result) > READ_OUTPUT_MAX_BYTES:
                result["runs"].pop()
                if not result["runs"]:
                    raise ValueError("Run metadata exceeds 30000 bytes")
                result["nextCursor"] = result["runs"][-1]["runId"]
                break
        else:
            result["nextCursor"] = None
    return result


def _slice(item: dict, field: str, offset: int, count: int) -> dict:
    text = item[field]
    page = {**item, field: text[offset:offset + count]}
    if offset + count < len(text):
        page.update(truncated=True, textTruncated=True, totalChars=len(text), nextTextOffset=offset + count)
    return page


def _fit_first(render, count: int) -> dict:
    page = render(count)
    if _page_bytes(page) <= READ_OUTPUT_MAX_BYTES:
        return page
    low, high = 0, count
    while low + 1 < high:
        mid = (low + high) // 2
        if _page_bytes(render(mid)) <= READ_OUTPUT_MAX_BYTES:
            low = mid
        else:
            high = mid
    if not low:
        raise ValueError("Output metadata exceeds 30000 bytes")
    return render(low)


def _summary_page(info: dict, args: dict) -> dict:
    offset = args.get("textOffset", 0)
    size = args.get("maxCharsPerItem", 4000)
    _trim_metadata(info, "artifacts", 10000)
    output_id = "output:" + info["runId"]
    if args.get("messageId") == output_id and "structuredOutput" in info:
        info["messageId"] = output_id
        info["summary"] = json.dumps(info.pop("structuredOutput"), ensure_ascii=False)
        info["structuredOutputText"] = True
    elif args.get("messageId", info["messageId"]) != info["messageId"]:
        raise ValueError("Message does not match run summary")

    def render(count):
        page = _slice(info, "summary", offset, count)
        if page.get("textTruncated"):
            page["note"] = NOTE
        return page

    if "structuredOutput" in info and byte_size(render(size)) > READ_OUTPUT_MAX_BYTES:
        info.pop("structuredOutput")
        info.update(structuredOutputTruncated=True, structuredOutputMessageId=output_id)
    return _fit_first(render, size)


def _message(row: Row, activity: bool, secrets: tuple[str, ...]) -> dict | None:
    lines, ids = [], []
    for part in _parts(row):
        kind = part.get("type")
        if kind == "text":
            lines.append(str(part.get("content", "")))
        elif kind == "code" and not activity:
            lines.append(str(part.get("content", "")))
        elif kind == "artifact_ref":
            ids.append(part["artifactId"])
            if activity:
                lines.append(f"[artifact_ref] {part['artifactId']}")
        elif activity:
            if kind == "thinking":
                lines.append("[thinking] " + str(part.get("content", "")))
            else:
                lines.append(f"[{kind}] " + json.dumps(_redact(part, secrets), ensure_ascii=False))
    if not lines and not ids:
        return None
    item = {"messageId": row["id"], "runId": row["run_id"], "agentId": row["agent_id"],
            "role": row["role"], "createdAt": row["created_at"], "artifactIds": list(dict.fromkeys(ids)),
            "text": redact_sensitive_text("\n".join(lines), secrets)}
    _trim_metadata(item, "artifactIds")
    return item


def _messages(db: Connection, args: dict, conversation: str, secrets: tuple[str, ...]) -> dict:
    activity = args["view"] == "activity"
    where, params = ["conversation_id=?"], [conversation]
    if not activity:
        where.append("role IN ('agent','user')")
    if "runId" in args:
        where.append("run_id=?")
        params.append(args["runId"])
    forward = "afterCursor" in args
    order, op = ("ASC", ">") if forward else ("DESC", "<")
    if "messageId" in args:
        where.append("id=?")
        params.append(args["messageId"])
    elif cursor := args.get("afterCursor") or args.get("beforeCursor"):
        if not (forward and cursor == "start"):
            where.append(f"(created_at,rowid) {op} (SELECT created_at,rowid FROM messages WHERE id=? AND conversation_id=?)")
            params.extend((cursor, conversation))
    limit = args.get("limit", 10)

    def visible_items():
        # A batch may consist entirely of hidden tool or thinking messages.
        batch_size = max(32, limit + 1)
        boundary = ()
        while True:
            seek = f" AND (created_at,rowid) {op} (?,?)" if boundary else ""
            rows = db.execute(f"""SELECT rowid,id,role,run_id,agent_id,created_at,parts FROM messages
                WHERE {' AND '.join(where)}{seek} ORDER BY created_at {order},rowid {order} LIMIT ?""",
                (*params, *boundary, batch_size))
            count = 0
            for row in rows:
                count += 1
                boundary = (row["created_at"], row["rowid"])
                if item := _message(row, activity, secrets):
                    yield item
            if count < batch_size:
                return

    offset, size = args.get("textOffset", 0), args.get("maxCharsPerItem", DEFAULT_MAX_CHARS_PER_ITEM)
    page = {"conversationId": conversation, "messages": [], "nextCursor": None}
    for item in visible_items():
        if len(page["messages"]) == limit:
            break

        def render(count):
            entry = _slice(item, "text", offset, count)
            result = {**page, "messages": [*page["messages"], entry], "nextCursor": item["messageId"]}
            if entry.get("textTruncated"):
                result["note"] = NOTE
            return result

        candidate = render(size)
        if _page_bytes(candidate) > READ_OUTPUT_MAX_BYTES:
            if page["messages"]:
                break
            candidate = _fit_first(render, size)
        page = candidate
    else:
        page["nextCursor"] = None
    if "messageId" in args and not page["messages"]:
        raise ValueError("Message not found in requested scope")
    return page


def read_output(args: dict, ctx: ToolContext) -> dict:
    conversation = args.get("conversationId")
    if not conversation and not args.get("runId"):
        raise ValueError("Specify runId or conversationId")
    if "beforeCursor" in args and "afterCursor" in args:
        raise ValueError("Specify only one cursor")
    if args.get("view") == "diff":
        if not args.get("runId"):
            raise ValueError("Worktree diff requires runId")
        with db_read() as db:
            row = _run(db, args["runId"], ctx.conversation_id, conversation)
            task = db.execute("SELECT worktree_result_json FROM delegated_tasks WHERE child_run_id=?",
                              (row["id"],)).fetchone()
            snapshot = parse_json(task[0], {}) if task else {}
            secrets = _secrets(db)
        if not snapshot.get("commit"):
            raise ValueError("No settled worktree diff for this run")
        text = snapshot["diff"]
        if snapshot["diffTruncated"]:
            text = patch(snapshot["repo"], snapshot["baseCommit"], snapshot["commit"])
        item = {"runId": row["id"], "diff": redact_sensitive_text(text, secrets)}
        return _fit_first(lambda n: _slice(item, "diff", args.get("textOffset", 0), n),
                          args.get("maxCharsPerItem", 20000))
    if args.get("textOffset") and not args.get("messageId"):
        raise ValueError("textOffset requires messageId")
    with db_read() as db:
        row = None
        if "runId" in args:
            row = _run(db, args["runId"], ctx.conversation_id, conversation)
            conversation = row["conversation_id"]
        else:
            _check_access(db, ctx.conversation_id, conversation)
        secrets = _secrets(db)
        if args.get("view", "summary") != "summary":
            return _messages(db, args, conversation, secrets)
        if row is None and (mid := args.get("messageId")):
            source = db.execute("SELECT run_id FROM messages WHERE id=? AND conversation_id=?", (mid, conversation)).fetchone()
            run_id = source[0] if source else mid.removeprefix("output:")
            row = _run(db, run_id, ctx.conversation_id, conversation)
        if row is None:
            row = db.execute("""SELECT * FROM agent_runs WHERE conversation_id=?
                ORDER BY started_at DESC,rowid DESC LIMIT 1""", (conversation,)).fetchone()
            if row is None:
                raise ValueError("Conversation has no runs")
        return _summary_page(_summary(db, row, secrets), args)


waiting_edges: Counter[tuple[str, str]] = Counter()


def _add_wait(caller: str, target: str) -> None:
    if caller == target:
        raise ValueError("Cannot wait on current run")
    pending, seen = [target], set()
    while pending:
        node = pending.pop()
        if node == caller:
            raise ValueError("Circular wait detected")
        if node not in seen:
            seen.add(node)
            pending.extend(b for a, b in waiting_edges if a == node)
    waiting_edges[caller, target] += 1


def _wait_result(target: str, caller: str, until_output: bool, timeout: bool = False) -> dict | None:
    with db_read() as db:
        row = _run(db, target, caller)
        state = row["state"]
        result = {"runId": target, "state": state, "timedOut": False}
        if state in TERMINAL or (until_output and row["structured_output_json"] is not None):
            info = _summary(db, row, _secrets(db), structured=until_output)
            if state == "waiting_signal":
                result["waitingForApproval"] = True
            result.update(summary=info["summary"][:500], artifactIds=[a["id"] for a in info["artifacts"]])
            _trim_metadata(result, "artifactIds")
            if "structuredOutput" in info:
                result["output"] = info["structuredOutput"]
                if byte_size(result) > READ_OUTPUT_MAX_BYTES:
                    result.pop("output")
                    result.update(structuredOutputTruncated=True, structuredOutputMessageId="output:" + target)
            return result
        if timeout:
            result.update(timedOut=True, waitingForApproval=state == "waiting_signal",
                          next="Target run is still active. Call wait_agent_run again if you still need its result.")
            return result
    return None


async def wait_agent_run(args: dict, ctx: ToolContext) -> dict:
    target = args["runId"]
    until_output = args.get("untilOutput", False)
    edge = (ctx.run_id, target)
    _add_wait(*edge)
    queue, unsubscribe = event_bus.subscribe()
    abort = asyncio.create_task(ctx.abort_event.wait())

    async def wait_events():
        while True:
            event = (await queue.get()).event
            if event.get("runId") == target and (event["type"] in ("run.state", "run.end")
                    or (until_output and event["type"] == "run.output_submitted")):
                if result := _wait_result(target, ctx.conversation_id, until_output):
                    return result

    listener = asyncio.create_task(wait_events())
    try:
        if ctx.abort_event.is_set():
            raise asyncio.CancelledError
        if result := _wait_result(target, ctx.conversation_id, until_output):
            return result
        await asyncio.wait((abort, listener), timeout=args.get("timeoutMs", 30000) / 1000,
                           return_when=asyncio.FIRST_COMPLETED)
        if ctx.abort_event.is_set():
            raise asyncio.CancelledError
        if listener.done():
            return listener.result()
        return _wait_result(target, ctx.conversation_id, until_output, timeout=True)
    finally:
        unsubscribe()
        waiting_edges[edge] -= 1
        if not waiting_edges[edge]:
            del waiting_edges[edge]
        listener.cancel()
        abort.cancel()
        await asyncio.gather(listener, abort, return_exceptions=True)
