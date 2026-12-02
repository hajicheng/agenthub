from __future__ import annotations

import asyncio
import json
import os
import time
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.db.bootstrap import bootstrap_database
from app.db.client import db_read, db_tx
from app.runner.agent_runner import agent_runner
from app.services.background_task_service import background_task_service
from app.tools.command_scope import MAX_LOG_BYTES, CommandProcess, log_path
from app.tools.types import ToolContext
from test_orchestration_graph import group, install_adapters, next_event, send


def call(name: str, **args) -> dict:
    return {"toolName": name, "args": args}


def hold_turn(monkeypatch, model, index: int, *, cleanup_gate: asyncio.Event | None = None):
    create = model.create
    started = asyncio.Event()

    async def generate(**kwargs):
        if len(model.requests) != index:
            return await create(**kwargs)
        model.requests.append(deepcopy(kwargs))

        async def stream():
            try:
                for text in ("最后", "几个字"):
                    yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text, tool_calls=[]), finish_reason=None)])
                started.set()
                await asyncio.Future()
            finally:
                if cleanup_gate:
                    await cleanup_gate.wait()
        return stream()

    monkeypatch.setattr(model, "create", generate)
    return started


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["abort", "pause"])
async def test_stop_flushes_last_delta_and_titles_locally(group, monkeypatch, action):
    client, url, events = group
    conv = url.rsplit("/", 1)[-1]
    await client.patch(url, json={"title": "新对话"})
    model, _ = install_adapters(monkeypatch, [])
    started = hold_turn(monkeypatch, model, 0)
    run = (await send(client, url))["runIds"][0]
    await asyncio.wait_for(started.wait(), 3)
    response = await client.post(f"/api/runs/{run}/abort", json={"action": action})
    assert response.status_code == 200
    await next_event(events, "run.end", runId=run)
    with db_read() as conn:
        message = conn.execute("SELECT parts, status FROM messages WHERE run_id = ?", (run,)).fetchone()
        assert json.loads(message["parts"]) == [{"type": "text", "content": "最后几个字"}]
        assert message["status"] == "aborted"
        row = conn.execute("SELECT * FROM agent_runs WHERE id = ?", (run,)).fetchone()
        assert row["state"] == ("paused" if action == "pause" else "aborted")
        assert conn.execute("SELECT title FROM conversations WHERE id = ?", (conv,)).fetchone()[0] == "Review my project"


@pytest.mark.asyncio
async def test_finalizing_barrier_waits_for_model_cleanup(group, monkeypatch, exported_spans):
    client, url, events = group
    model, _ = install_adapters(monkeypatch, ["Next reply"])
    gate = asyncio.Event()
    started = hold_turn(monkeypatch, model, 0, cleanup_gate=gate)
    first = (await send(client, url))["runIds"][0]
    await started.wait()
    await client.post(f"/api/runs/{first}/abort")
    next_run = (await send(client, url))["runIds"][0]
    await asyncio.sleep(0.15)
    assert len(model.requests) == 1
    gate.set()
    await next_event(events, "run.end", runId=next_run)
    waits = [span for span in exported_spans() if span.name == "runtime.finalizing_wait"]
    assert waits and waits[0].attributes["langfuse.observation.metadata.waited_ms"] >= 100


@pytest.mark.asyncio
@pytest.mark.parametrize("same_run", [True, False])
async def test_pause_resume_and_new_turn_reuse_completed_tools(group, monkeypatch, exported_spans, same_run):
    client, url, events = group
    model, _ = install_adapters(monkeypatch, [[call("fs_list", path="."), call("fs_list", path=".")], "Resumed reply"])
    started = hold_turn(monkeypatch, model, 1)
    first = (await send(client, url))["runIds"][0]
    await asyncio.wait_for(started.wait(), 3)
    assert (await client.post(f"/api/runs/{first}/abort", json={"action": "pause"})).status_code == 200
    await next_event(events, "run.end", runId=first)
    await asyncio.sleep(0)
    if same_run:
        assert (await client.post(f"{url}/runs/{first}/resume")).status_code == 200
        final = first
    else:
        final = (await send(client, url))["runIds"][0]
    await next_event(events, "run.end", runId=final, status="complete")
    outgoing = model.requests[-1]["messages"]
    assert sum(message["role"] == "tool" for message in outgoing) == 2
    assert sum(len(message.get("tool_calls", [])) for message in outgoing) == 2
    spans = exported_spans()
    phases = [span for span in spans if span.name == "agenthub.run.phase"]
    if same_run:
        assert len(phases) == 2 and phases[0].context.trace_id == phases[1].context.trace_id
        assert phases[0].attributes["langfuse.observation.metadata.status"] == "paused"
    else:
        assert any(span.name == "context.inherit_tools" for span in spans)
        with db_read() as conn:
            assert conn.execute("SELECT state FROM agent_runs WHERE id = ?", (first,)).fetchone()[0] == "aborted"


def slow_command() -> str:
    if os.name == "nt":
        return '1..10 | ForEach-Object { Write-Output "line$_"; Start-Sleep -Milliseconds 500 }'
    return 'for i in $(seq 1 10); do echo "line$i"; sleep 0.5; done'


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["abort", "pause"])
async def test_real_command_stop_preserves_partial_logs(group, monkeypatch, action):
    client, url, events = group
    await client.patch(url, json={"approvalMode": "full"})
    install_adapters(monkeypatch, [[call("bash", command=slow_command())]])
    run = (await send(client, url))["runIds"][0]
    while True:
        delta = await next_event(events, "tool.output.delta", runId=run)
        if "line3" in delta["chunk"]:
            break
    snapshot = (await client.get(f"{url}/runs")).json()
    assert "line3" in snapshot["toolOutputs"][delta["callId"]]["stdout"]
    start = time.monotonic()
    assert (await client.post(f"/api/runs/{run}/abort", json={"action": action})).status_code == 200
    await next_event(events, "run.end", runId=run)
    assert time.monotonic() - start < 0.5
    messages = (await client.get(f"{url}/messages")).json()["messages"]
    result = next(part["result"] for message in messages for part in message["parts"] if part["type"] == "tool_result")
    assert result["aborted"] and result["action"] == action
    assert "line3" in result["stdout"] and "line10" not in result["stdout"]
    log = (await client.get(f"{url}/tool-logs/{delta['callId']}")).json()
    assert "line3" in log["content"]


@pytest.mark.asyncio
async def test_background_handoff_and_independent_cancel(group, monkeypatch, exported_spans):
    client, url, events = group
    conv = url.rsplit("/", 1)[-1]
    await client.patch(url, json={"approvalMode": "full"})
    model, _ = install_adapters(monkeypatch, [[call("bash", command=slow_command())], "Main chat works"])
    run = (await send(client, url))["runIds"][0]
    delta = await next_event(events, "tool.output.delta", runId=run)
    call_id = delta["callId"]
    endpoint = f"{url}/runs/{run}/tools/{call_id}/background"
    response = await client.post(endpoint)
    assert response.status_code == 202
    task = response.json()["task"]
    await next_event(events, "run.end", runId=run, status="complete")
    assert background_task_service.commands[task["id"]].returncode() is None
    new_run = (await send(client, url))["runIds"][0]
    await next_event(events, "run.end", runId=new_run, status="complete")
    cancelled = await client.post(f"{url}/background-tasks/{task['id']}/cancel")
    assert cancelled.json()["task"]["status"] == "cancelled"
    assert "line1" in (await client.get(f"{url}/background-tasks/{task['id']}/log")).json()["content"]
    spans = exported_spans()
    traced = [span for span in spans if span.name in ("background_task.run", "background_task.cancel", "background_task.handoff")]
    assert len(traced) == 3 and len({span.context.trace_id for span in traced}) == 1
    assert all(span.attributes["session.id"] == conv for span in traced)
    assert (await client.get(f"/api/conversations/other/background-tasks/{task['id']}/log")).status_code == 404
    assert (await client.get(f"/api/conversations/other/tool-logs/{call_id}")).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["edit", "regenerate"])
async def test_edit_and_regenerate_rollback_restore_messages_and_artifacts(group, monkeypatch, operation):
    client, url, events = group
    install_adapters(monkeypatch, [[call("write_artifact", type="document", title="Original", content={"markdown": "original body"})], "Original answer"])
    first = (await send(client, url))["runIds"][0]
    await next_event(events, "run.end", runId=first, status="complete")
    before = (await client.get(f"{url}/messages")).json()["messages"]
    with db_read() as conn:
        artifacts = [dict(row) for row in conn.execute("SELECT * FROM artifacts")]
    model, _ = install_adapters(monkeypatch, [])
    started = hold_turn(monkeypatch, model, 0)
    if operation == "edit":
        response = await client.post(f"/api/messages/{before[0]['id']}/edit", json={"conversationId": url.rsplit('/', 1)[-1], "content": "Edited prompt"})
    else:
        response = await client.post(f"{url}/regenerate")
    assert response.status_code in (200, 202), response.text
    run = response.json()["runIds"][0]
    await asyncio.wait_for(started.wait(), 3)
    assert (await client.post(f"/api/runs/{run}/abort", json={"action": "rollback"})).status_code == 200
    await next_event(events, "run.end", runId=run)
    assert (await client.get(f"{url}/messages")).json()["messages"] == before
    with db_read() as conn:
        assert [dict(row) for row in conn.execute("SELECT * FROM artifacts")] == artifacts


@pytest.mark.asyncio
async def test_log_limits_ownership_and_restart_recovery(group):
    client, url, _ = group
    conv = url.rsplit("/", 1)[-1]
    ctx = ToolContext(conv, ".", "ag_orchestrator", "limit-test", asyncio.Event(), call_id="bounded_log")
    process = CommandProcess("unused", ".", 30, ctx)
    import codecs
    process.decoders = {stream: codecs.getincrementaldecoder("utf-8")("replace") for stream in process.tails}
    process.append("stdout", b"x" * (MAX_LOG_BYTES + 100))
    assert process.path.stat().st_size == MAX_LOG_BYTES
    assert len(process.tails["stdout"].encode()) <= 32768
    assert (await client.get(f"{url}/tool-logs/bounded_log")).status_code == 404
    with pytest.raises(ValueError):
        log_path("../outside")
    with db_tx() as conn:
        conn.execute("""INSERT INTO background_tasks (id, conversation_id, kind, title, command_or_tool, status, created_at, updated_at)
                        VALUES ('stale', ?, 'bash', 'Old command', 'unused', 'running', 0, 0)""", (conv,))
        bootstrap_database(conn)
    background_task_service.recover()
    tasks = (await client.get(f"{url}/background-tasks")).json()["tasks"]
    assert tasks[0]["status"] == "failed" and "服务重启" in tasks[0]["error"]


@pytest.mark.asyncio
async def test_pause_expires_approval_and_resume_rechecks_it(group, monkeypatch):
    client, url, events = group
    install_adapters(monkeypatch, [[call("fs_write", path="paused.txt", content="approved later")], "Finished"])
    run = (await send(client, url))["runIds"][0]
    first = (await next_event(events, "tool.approval.pending"))["approval"]
    assert (await client.post(f"/api/runs/{run}/abort", json={"action": "pause"})).status_code == 200
    await next_event(events, "run.end", runId=run)
    assert (await client.get(f"{url}/pending-approvals")).json()["approvals"] == []
    await asyncio.sleep(0)
    assert (await client.post(f"{url}/runs/{run}/resume")).status_code == 200
    second = (await next_event(events, "tool.approval.pending"))["approval"]
    assert second["id"] != first["id"] and second["args"] == first["args"]
    assert (await client.post(f"{url}/pending-approvals/{second['id']}", json={"action": "approve"})).status_code == 200
    await next_event(events, "run.end", runId=run, status="complete")


@pytest.mark.asyncio
async def test_pause_resume_cascades_to_running_child(group, monkeypatch):
    client, url, events = group
    entered = asyncio.Event()
    attempts = 0

    async def work(abort_event):
        nonlocal attempts
        attempts += 1
        entered.set()
        if attempts == 1:
            await asyncio.Future()

    install_adapters(monkeypatch, [[{"agentId": "ag_pm", "task": "Child assignment"}], "Collected child result"], work)
    run = (await send(client, url))["runIds"][0]
    approval = (await next_event(events, "tool.approval.pending"))["approval"]
    await client.post(f"{url}/pending-approvals/{approval['id']}", json={"action": "approve"})
    await asyncio.wait_for(entered.wait(), 3)
    with db_read() as conn:
        child = conn.execute("SELECT id FROM agent_runs WHERE parent_run_id = ?", (run,)).fetchone()[0]
    await client.post(f"/api/runs/{run}/abort", json={"action": "pause"})
    await agent_runner.wait_for_prior_finalizing(url.rsplit('/', 1)[-1])
    with db_read() as conn:
        assert {row[0] for row in conn.execute("SELECT state FROM agent_runs WHERE id IN (?, ?)", (run, child))} == {"paused"}
    assert (await client.post(f"{url}/runs/{run}/resume")).status_code == 200
    await next_event(events, "run.end", runId=run, status="complete")
    assert attempts == 2


@pytest.mark.asyncio
async def test_reused_provider_call_ids_cannot_overwrite_another_conversations_log(group, monkeypatch):
    client, url, events = group
    await client.patch(url, json={"approvalMode": "full"})
    install_adapters(monkeypatch, [[call("bash", command="echo first-private-output")], "First done"])
    first = (await send(client, url))["runIds"][0]
    original_call = (await next_event(events, "tool.call", toolName="bash"))["callId"]
    await next_event(events, "run.end", runId=first, status="complete")
    created = await client.post("/api/conversations", json={"mode": "single", "agentIds": ["ag_orchestrator"]})
    other = f"/api/conversations/{created.json()['conversation']['id']}"
    await client.patch(other, json={"approvalMode": "full"})
    install_adapters(monkeypatch, [[call("bash", command="echo second-private-output")], "Second done"])
    second = (await send(client, other))["runIds"][0]
    second_call = (await next_event(events, "tool.call", toolName="bash"))["callId"]
    await next_event(events, "run.end", runId=second, status="complete")
    assert original_call != second_call
    assert (await client.get(f"{other}/tool-logs/{original_call}")).status_code == 404
    assert "first-private-output" in (await client.get(f"{url}/tool-logs/{original_call}")).json()["content"]
    assert "second-private-output" not in (await client.get(f"{url}/tool-logs/{original_call}")).json()["content"]
