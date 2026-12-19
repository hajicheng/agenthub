import asyncio
import json

import httpx
import pytest

from app.db.client import close_db, db_read, db_tx, init_db
from app.runner.durable_runtime import DurableRuntime
from app.runner.run_queue import publish
from app.services import agent_output_service as service
from app.services.event_bus import event_bus
from app.services.provider_mcp import AgentHubLocalMcpServer
from app.services.settings_service import update_app_settings
from app.tools.registry import tool_registry
from app.tools.types import ToolContext


@pytest.fixture
def ctx():
    close_db()
    init_db(":memory:")
    with db_tx() as db:
        db.executemany("""INSERT INTO conversations(id,title,mode,agent_ids,created_at,updated_at)
                          VALUES (?,'Test','group','[]',0,0)""", [("c",), ("d",)])
        db.executemany("""INSERT INTO agent_runs(id,conversation_id,agent_id,parent_run_id,status,state,started_at)
                          VALUES (?,?,'ag_pm',?,?,?,1)""",
                       [(key, conv, parent, state, state) for key, conv, parent, state in [
                           ("a", "c", None, "running"), ("b", "c", "a", "running"),
                           ("r", "c", "a", "complete"), ("other", "d", None, "complete")]])
    yield ToolContext("c", ".", "ag_pm", "a", asyncio.Event())
    close_db()


def message(mid, *parts, role="agent"):
    with db_tx() as db:
        db.execute("""INSERT INTO messages(id,conversation_id,role,parts,status,run_id,created_at)
                      VALUES (?,'c',?,?,'complete','r',0)""", (mid, role, json.dumps(parts)))


def test_summary_and_views(ctx):
    summary = lambda: service.extract_run_summary("r")
    assert "without text" in summary()["summary"]
    with db_tx() as db:
        db.execute("""INSERT INTO artifacts(id,conversation_id,type,title,content,created_by_agent_id,created_at)
                      VALUES('art','c','document','Report','{}','ag_pm',1)""")
    ref = {"type": "artifact_ref", "artifactId": "art"}
    message("m1", ref, ref)
    assert "1 artifact" in summary()["summary"]
    assert summary()["artifacts"] == [{"id": "art", "title": "Report", "version": 1, "type": "document"}]
    message("m2", {"type": "tool_use", "toolName": "report_task_result", "args": {"summary": "fallback"}})
    assert summary()["summary"] == "fallback"
    message("m3", {"type": "text", "content": "draft"})
    message("m4", {"type": "text", "content": "final"}, {"type": "thinking", "content": "internal"},
            {"type": "tool_result", "result": {"apiKey": "sensitive"}})
    message("m5", {"type": "text", "content": "request"}, role="user")
    assert summary()["summary"] == "final"
    with db_tx() as db:
        db.execute("UPDATE agent_runs SET state='failed',error='failure' WHERE id='r'")
    assert summary()["summary"] == "failure\nfinal"
    args = {"runId": "r", "view": "messages", "limit": 2}
    page = service.read_output(args, ctx)
    assert [m["text"] for m in page["messages"]] == ["request", "final"]
    earlier = service.read_output({**args, "beforeCursor": page["nextCursor"]}, ctx)
    assert [m["messageId"] for m in earlier["messages"]] == ["m3", "m1"]
    activity = service.read_output({"conversationId": "c", "view": "activity", "afterCursor": "start"}, ctx)
    assert activity["messages"][0]["messageId"] == "m1"
    assert "internal" in str(activity) and "report_task_result" in str(activity) and "sensitive" not in str(activity)


@pytest.mark.parametrize("view", ["summary", "messages", "activity"])
async def test_budget_and_continuations(ctx, view):
    original = "中文🌙\n" * 8000
    for i in range(4):
        message(str(i), {"type": "text", "content": original})
    args = {"runId": "r", "view": view, "maxCharsPerItem": 20000}
    assembled = ""
    while True:
        response = await tool_registry.execute("read_agent_output", args, ctx)
        assert response.ok, response.error
        page = response.value
        assert service.byte_size(page) <= 30000
        entry = page if view == "summary" else page["messages"][0]
        assembled += entry.get("summary", entry.get("text"))
        if not entry.get("textTruncated"):
            break
        assert page["note"] and entry["totalChars"] == len(original)
        args.update(messageId=entry["messageId"], textOffset=entry["nextTextOffset"])
    assert assembled == original
    if view != "summary":
        page = service.read_output({"runId": "r", "view": view, "maxCharsPerItem": 4000}, ctx)
        assert 1 < len(page["messages"]) < 4 and page["nextCursor"]


async def test_scope_and_filters(ctx):
    args = {"parentRunId": "a", "agentId": "ag_pm", "limit": 1}
    first = service.list_runs(args, ctx)
    assert first["runs"][0]["runId"] == "r"
    assert service.list_runs({**args, "cursor": first["nextCursor"]}, ctx)["runs"][0]["runId"] == "b"
    assert service.list_runs({**args, "states": ["running"]}, ctx)["nextCursor"] is None
    assert service.read_output({"runId": "other"}, ctx)["runId"] == "other"
    update_app_settings({"allowCrossConversationRead": False})
    for invalid in ({"runId": "other"}, {"runId": "r", "conversationId": "d"}, {"conversationId": "missing"},
                    {"runId": "r", "maxCharsPerItem": 20001}, {"runId": "r", "unknown": 1}):
        assert not (await tool_registry.execute("read_agent_output", invalid, ctx)).ok
    assert service.read_output({"runId": "r"}, ctx)["runId"] == "r"


async def test_local_mcp(ctx, monkeypatch):
    monkeypatch.setenv("TEST_API_KEY", "environment-value")
    server = AgentHubLocalMcpServer(ctx, DurableRuntime("a", "c"), lambda *a, **kw: None)
    message("secret", {"type": "text", "content": f"sk-secret-token Bearer abcde environment-value {server.token}"})
    async with server.listen() as url, httpx.AsyncClient(trust_env=False) as client:
        async def rpc(method, **params):
            reply = await client.post(url, headers={"Authorization": "Bearer " + server.token},
                                      json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            return reply.json()["result"]
        names = {tool["name"] for tool in (await rpc("tools/list"))["tools"]}
        assert {"list_agent_runs", "read_agent_output", "wait_agent_run"} <= names
        for name, args in (("list_agent_runs", {}), ("read_agent_output", {"runId": "r"})):
            result = await rpc("tools/call", name=name, arguments=args)
            assert not result["isError"] and "[REDACTED]" in str(result)
            assert all(s not in str(result) for s in ("sk-secret", "abcde", "environment-value", server.token))
    with db_read() as db:
        assert not db.execute("SELECT 1 FROM tool_approvals").fetchone()


async def test_read_omitted_handoff_via_mcp(ctx):
    from app.adapters.external.history import select_history

    text = "中文代码" * 10000
    message("long", {"type": "code", "content": text}, {"type": "thinking", "content": "private"})
    plan = select_history([{"role": "user", "peerMessageId": "long", "content": text}], "c", 4096)
    assert plan.omitted == ["long"]
    server = AgentHubLocalMcpServer(ctx, DurableRuntime("a", "c"), lambda *a, **kw: None)
    args = {"conversationId": "c", "view": "messages", "messageId": plan.omitted[0], "maxCharsPerItem": 4000}
    assembled = ""
    for _ in range(12):
        result = await server.call("read_agent_output", args)
        assert not result["isError"]
        entry = json.loads(result["content"][0]["text"])["messages"][0]
        assembled += entry["text"]
        if "nextTextOffset" not in entry:
            break
        args["textOffset"] = entry["nextTextOffset"]
    assert assembled == text


async def test_wait_race(ctx, monkeypatch):
    original = event_bus.subscribe

    def race():
        subscription = original()
        with db_tx() as db:
            db.execute("UPDATE agent_runs SET state='complete' WHERE id='b'")
        return subscription

    monkeypatch.setattr(event_bus, "subscribe", race)
    result = await asyncio.wait_for(service.wait_agent_run({"runId": "b"}, ctx), 0.5)
    assert result["state"] == "complete" and not result["timedOut"]


async def test_wait_cycle_abort_timeout(ctx):
    with pytest.raises(ValueError, match="current run"):
        await service.wait_agent_run({"runId": "a"}, ctx)
    waiter = asyncio.create_task(service.wait_agent_run({"runId": "b"}, ctx))
    await asyncio.sleep(0)
    other = ToolContext("c", ".", "ag_pm", "b", asyncio.Event())
    with pytest.raises(ValueError, match="Circular"):
        await service.wait_agent_run({"runId": "a"}, other)
    ctx.abort_event.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(waiter, 0.5)
    assert not service.waiting_edges
    with db_tx() as db:
        db.execute("UPDATE agent_runs SET state='waiting_signal' WHERE id='a'")
    result = await service.wait_agent_run({"runId": "a", "timeoutMs": 10}, other)
    assert result["timedOut"] and result["waitingForApproval"]


async def test_submit_output(ctx):
    async def submit(value):
        return await tool_registry.execute("submit_output", {"output": value}, ctx)
    assert not (await submit({})).ok
    with db_tx() as db:
        db.execute("UPDATE agent_runs SET output_schema_json=? WHERE id='a'",
                   (json.dumps({"type": "object", "properties": {"n": {"type": "integer"}}}),))
    assert "n:" in (await submit({"n": "invalid"})).error
    assert not (await submit({"s": "字" * 70000})).ok
    other = ToolContext("c", ".", "ag_pm", "b", asyncio.Event())
    waiter = asyncio.create_task(service.wait_agent_run({"runId": "a", "untilOutput": True}, other))
    await asyncio.sleep(0)
    publish("c", "run.state", runId="b", state="complete")
    assert (await submit({"n": 42})).ok
    assert (await asyncio.wait_for(waiter, 1))["output"] == {"n": 42}
    assert service.read_output({"runId": "a"}, other)["structuredOutput"] == {"n": 42}


async def test_large_structured_output_continuation(ctx):
    with db_tx() as db:
        db.execute("UPDATE agent_runs SET output_schema_json='{}' WHERE id='a'")
    value = {"text": "中文🌙" * 9000}
    assert (await tool_registry.execute("submit_output", {"output": value}, ctx)).ok
    initial = service.read_output({"runId": "a"}, ctx)
    assert initial["structuredOutputTruncated"] and service.byte_size(initial) <= 30000
    args = {"runId": "a", "messageId": initial["structuredOutputMessageId"], "maxCharsPerItem": 20000}
    text = ""
    while True:
        page = service.read_output(args, ctx)
        assert service.byte_size(page) <= 30000
        text += page["summary"]
        if "nextTextOffset" not in page:
            break
        args["textOffset"] = page["nextTextOffset"]
    assert json.loads(text) == value


async def test_terminal_event_wakes_waiter(ctx):
    waiter = asyncio.create_task(service.wait_agent_run({"runId": "b"}, ctx))
    await asyncio.sleep(0)
    with db_tx() as db:
        db.execute("UPDATE agent_runs SET state='failed',error='offline' WHERE id='b'")
    publish("c", "run.end", runId="b", status="failed")
    result = await asyncio.wait_for(waiter, 1)
    assert result["summary"] == "offline"
    assert not service.waiting_edges


def test_output_migration_preserves_existing_runs():
    import sqlite3
    from app.db.bootstrap import bootstrap_database

    with sqlite3.connect(":memory:") as db:
        db.execute("""CREATE TABLE agent_runs(id TEXT PRIMARY KEY, conversation_id TEXT, agent_id TEXT,
                   trigger_message_id TEXT, status TEXT, error TEXT, parent_run_id TEXT, usage TEXT,
                   started_at INTEGER, finished_at INTEGER)""")
        db.execute("INSERT INTO agent_runs(id,status) VALUES('old','complete')")
        bootstrap_database(db)
        bootstrap_database(db)
        assert db.execute("SELECT state,output_schema_json,structured_output_json FROM agent_runs").fetchone() == (
            "complete", None, None)
        assert not db.execute("SELECT 1 FROM delegated_tasks").fetchone()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def add_task(db, child="b", parent="a"):
    db.execute("""INSERT INTO delegated_tasks(id,conversation_id,parent_run_id,child_run_id,
                  target_agent_id,task_prompt,created_at) VALUES(?,'c',?,?,'ag_pm','test',0)""",
               ("task-" + child, parent, child))


def test_settle_transaction(ctx):
    from app.runner.delegated_tasks import settle_task

    with db_tx() as db:
        add_task(db)
        db.execute("UPDATE agent_runs SET state='failed',error='offline' WHERE id='b'")
        settle_task(db, "b", "failed")
        assert db.execute("SELECT result_summary FROM delegated_tasks").fetchone()[0] == "offline"
        assert db.in_transaction


async def test_dispatch_identity(ctx):
    from app.tools.types import ToolResult

    async def capture(args, dispatch):
        return ToolResult(True, dispatch)

    ctx.message_id = "msg"
    ctx.delegate_task = capture
    ids = []
    for call in ("one", "two", "one"):
        ctx.call_id = call
        result = await tool_registry.execute("delegate_task", {"mode": "sync", "agentId": "ag_pm", "task": call}, ctx)
        ids.append(result.value)
    assert ids == ["msg.one", "msg.two", "msg.one"]


@pytest.mark.parametrize("name", ["task_status", "task_cancel", "read_agent_output"])
async def test_queue_owner(ctx, name, monkeypatch):
    from app.runner import delegated_tasks

    with db_tx() as db:
        add_task(db, "r")
        delegated_tasks.settle_task(db, "r", "complete")
        db.execute("UPDATE agent_runs SET parent_queue_run_id='a',parent_run_id=NULL WHERE id='b'")
    ctx.run_id = "b"
    notified = []
    monkeypatch.setattr(delegated_tasks, "publish_queue", lambda conv, run: notified.append(run))
    args = {"runId": "r"} if name == "read_agent_output" else {"taskId": "task-r"}
    assert (await tool_registry.execute(name, args, ctx)).ok
    assert notified == ["a"]


def test_ordinary_code_survives_redaction(ctx, monkeypatch):
    monkeypatch.setenv("FEATURE_KEY", "local")
    text = "local " + "function_name_".ljust(43, "x")
    assert service.redact_sensitive_text(text) == text
    monkeypatch.setenv("FEATURE_KEY", "test-value12")
    assert service.redact_sensitive_text("test-value12") == "[REDACTED]"


def test_messages_batches(ctx):
    message("first", {"type": "text", "content": "first"})
    for i in range(75):
        message(str(i), {"type": "thinking", "content": "private"})
    message("last", {"type": "text", "content": "last"})
    queries = []
    with db_read() as db:
        db.set_trace_callback(queries.append)
        try:
            page = service.read_output({"runId": "r", "view": "messages", "limit": 1}, ctx)
            next_page = service.read_output({"runId": "r", "view": "messages", "limit": 1,
                                             "beforeCursor": page["nextCursor"]}, ctx)
        finally:
            db.set_trace_callback(None)
    assert page["nextCursor"] == "last" and next_page["messages"][0]["messageId"] == "first"
    scans = [q for q in queries if "FROM messages" in q and "ORDER BY" in q]
    assert scans and all("LIMIT" in q for q in scans)
    forward = service.read_output({"runId": "r", "view": "messages", "afterCursor": "start"}, ctx)
    assert [m["messageId"] for m in forward["messages"]] == ["first", "last"]
    assert forward["nextCursor"] is None


async def test_cancel_disposes_descendants(ctx):
    with db_tx() as db:
        db.execute("UPDATE agent_runs SET state='running',status='running',parent_run_id='b' WHERE id='r'")
        add_task(db)
        add_task(db, "r", "b")
    result = await tool_registry.execute("task_cancel", {"taskId": "task-b"}, ctx)
    assert result.ok, result.error
    with db_read() as db:
        assert {row[0] for row in db.execute("SELECT state FROM agent_runs WHERE id IN ('b','r')")} == {"aborted"}
        assert {row[0] for row in db.execute("SELECT delivery_status FROM delegated_tasks")} == {"disposed"}


def test_settle_uses_supplied_transaction(ctx):
    import sqlite3
    from contextlib import closing
    from app.runner.delegated_tasks import settle_task

    with closing(sqlite3.connect(":memory:")) as writer:
        writer.row_factory = sqlite3.Row
        with db_read() as db:
            db.backup(writer)
        add_task(writer)
        writer.execute("UPDATE agent_runs SET state='failed',error='offline' WHERE id='b'")
        settle_task(writer, "b", "failed")
        assert writer.execute("SELECT result_summary FROM delegated_tasks").fetchone()[0] == "offline"


async def test_cancel_disposes_queued_descendants(ctx):
    from app.runner.delegated_tasks import settle_task

    with db_tx() as db:
        db.execute("UPDATE agent_runs SET parent_run_id='b' WHERE id='r'")
        add_task(db)
        add_task(db, "r", "b")
        settle_task(db, "r", "complete")
    result = await tool_registry.execute("task_cancel", {"taskId": "task-b"}, ctx)
    assert result.ok, result.error
    with db_read() as db:
        assert db.execute("SELECT status FROM run_message_queue").fetchone()[0] == "cancelled"
        assert tuple(db.execute("SELECT status,delivery_status FROM delegated_tasks WHERE child_run_id='r'").fetchone()) == (
            "complete", "disposed")
