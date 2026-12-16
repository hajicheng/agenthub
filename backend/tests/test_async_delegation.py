import asyncio

import pytest

from app.db.client import db_read
from app.runner.agent_runner import agent_runner
from app.tools.registry import tool_registry
from app.tools.types import ToolContext
from test_orchestration_graph import group, install_adapters, next_event, review, send


def lead(url, run_id):
    return ToolContext(url.rsplit("/", 1)[1], ".", "ag_orchestrator", run_id, asyncio.Event())


async def test_async_dispatch_coalesces_and_wakes_parent(group, monkeypatch):
    client, url, events = group
    release = asyncio.Event()

    async def work(abort):
        await release.wait()

    model, worker = install_adapters(monkeypatch, [[
        {"agentId": "ag_pm", "task": "Inspect", "mode": "async", "outputSchema": {"type": "object"}},
        {"agentId": "ag_reviewer", "task": "Review", "mode": "async"},
    ], "Waiting for results", "Received wake"], work)
    parent = (await send(client, url))["runIds"][0]
    for _ in range(2):
        pending = (await next_event(events, "dispatch.plan.pending"))["pendingPlan"]
        await review(client, url, pending, "approve")
    assert (await next_event(events, "run.end", runId=parent))["status"] == "complete"
    first, second = model.tool_results(1)
    assert first["taskId"] != second["taskId"] and first["childRunId"] != second["childRunId"]
    assert first["status"] == second["status"] == "running" and len(worker.inputs) == 2
    assert "submit_output" in worker.inputs[0].prompt and "submit_output" in worker.inputs[0].tool_names
    assert "submit_output" not in worker.inputs[1].prompt
    release.set()
    follow = await next_event(events, "run.start", agentId="ag_orchestrator")
    await next_event(events, "run.end", runId=follow["runId"])
    prompt = model.requests[-1]["messages"][-1]["content"]
    assert all(item["taskId"] in prompt for item in (first, second))
    assert "Result for Inspect" not in str(model.requests)
    owner = lead(url, follow["runId"])
    denied = await tool_registry.execute("task_status", {"taskId": first["taskId"]}, lead(url, second["childRunId"]))
    assert not denied.ok
    status = await tool_registry.execute("task_status", {"taskId": first["taskId"]}, owner)
    assert status.ok and "Result for Inspect" in status.value["summary"]
    assert (await tool_registry.execute("read_agent_output", {"runId": second["childRunId"]}, owner)).ok
    with db_read() as db:
        assert [r[0] for r in db.execute("SELECT status FROM run_message_queue")] == ["consumed"]
        assert [r[0] for r in db.execute("SELECT delivery_status FROM delegated_tasks")] == ["acknowledged"] * 2


@pytest.mark.parametrize("action", ["task_cancel", "task_status", "read_agent_output"])
async def test_timeout_and_dispose_before_delivery(group, monkeypatch, action):
    client, url, events = group
    await client.patch(url, json={"approvalMode": "full"})
    release = asyncio.Event()

    async def work(abort):
        await (abort if action == "task_cancel" else release).wait()

    model, _ = install_adapters(monkeypatch, [[{"agentId": "ag_pm", "task": "Slow", "timeoutMs": 50}],
                                              "Awaiting completion"], work)
    parent = (await send(client, url))["runIds"][0]
    await next_event(events, "run.end", runId=parent)
    item, = model.tool_results(1)
    assert item["status"] == "running" and "Do not poll" in item["next"]
    owner = lead(url, parent)
    args = {"taskId": item["taskId"]}
    assert (await tool_registry.execute("task_status", args, owner)).value["status"] == "running"
    if action != "task_cancel":
        release.set()
        await agent_runner.wait_for_phase(item["childRunId"])
    if action == "read_agent_output":
        args = {"runId": item["childRunId"]}
    result = await tool_registry.execute(action, args, owner)
    assert result.ok, result.error
    if action == "task_cancel":
        await agent_runner.wait_for_phase(item["childRunId"])
    await asyncio.sleep(0.1)
    with db_read() as db:
        task = db.execute("SELECT * FROM delegated_tasks").fetchone()
        assert task["mode"] == "async"
        if action == "task_cancel":
            assert task["status"] == "cancelled" and task["delivery_status"] == "disposed"
            assert db.execute("SELECT state FROM agent_runs WHERE id=?", (item["childRunId"],)).fetchone()[0] == "aborted"
        else:
            assert task["delivery_status"] == "acknowledged"
        assert not db.execute("SELECT 1 FROM run_message_queue WHERE status IN ('queued','consumed')").fetchone()
    assert len(model.requests) == 2


async def test_recovery_only_wakes_for_remaining_tasks(group, monkeypatch):
    client, url, events = group
    await client.patch(url, json={"approvalMode": "full"})
    release = asyncio.Event()

    async def work(abort):
        await release.wait()

    model, _ = install_adapters(monkeypatch, [[
        {"agentId": "ag_pm", "task": "A" * 200, "mode": "async"},
        {"agentId": "ag_reviewer", "task": "B", "mode": "async"},
    ], "Waiting", "Recovered"], work)
    # Stop just before dispatch so recovery must rely on the persistent notification.
    monkeypatch.setattr(agent_runner, "_schedule_wake", lambda *args: None)
    parent = (await send(client, url))["runIds"][0]
    await next_event(events, "run.end", runId=parent)
    first, second = model.tool_results(1)
    release.set()
    for item in (first, second):
        await agent_runner.wait_for_phase(item["childRunId"])
    owner = lead(url, parent)
    preview = await tool_registry.execute("read_agent_output", {
        "runId": first["childRunId"], "maxCharsPerItem": 100,
    }, owner)
    assert preview.value["textTruncated"]
    cancelled = await tool_registry.execute("task_cancel", {"taskId": second["taskId"]}, owner)
    assert cancelled.value["status"] == "complete"
    with db_read() as db:
        task = db.execute("SELECT * FROM delegated_tasks WHERE id=?", (second["taskId"],)).fetchone()
        assert task["delivery_status"] == "disposed" and task["result_summary"] == "Result for B"
    agent_runner.recover()
    follow = await next_event(events, "run.start", agentId="ag_orchestrator")
    await next_event(events, "run.end", runId=follow["runId"])
    wake = model.requests[-1]["messages"][-1]["content"]
    assert first["taskId"] in wake and second["taskId"] not in wake
    with db_read() as db:
        assert db.execute("SELECT count(*) FROM run_message_queue WHERE status='consumed'").fetchone()[0] == 1
