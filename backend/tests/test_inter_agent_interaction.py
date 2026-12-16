import asyncio
import os
from pathlib import Path

import pytest

from app.db.client import db_read, db_tx
from app.runner.durable_runtime import DurableRuntime
from app.services.hitl_approval import answer_question
from app.services.settings_service import update_app_settings
from app.tools.registry import tool_registry
from test_async_delegation import lead
from test_orchestration_graph import group, install_adapters, next_event, review, send


async def dispatch(group, monkeypatch, work=None):
    client, url, events = group
    model, worker = install_adapters(monkeypatch, [
        [{"agentId": "ag_pm", "task": "Inspect", "mode": "async"}],
        "Waiting", "First wake", "Second wake", "Done",
    ], work)
    parent = (await send(client, url))["runIds"][0]
    pending = (await next_event(events, "dispatch.plan.pending"))["pendingPlan"]
    await review(client, url, pending, "approve")
    await next_event(events, "run.end", runId=parent)
    return lead(url, parent), model.tool_results(1)[0], worker


async def test_follow_up_inherits_context_and_wakes_once(group, monkeypatch):
    tmp_path = Path(os.environ["AGENTHUB_DATA_DIR"]) / "inherited"
    tmp_path.mkdir()
    _, url, events = group
    owner, task, worker = await dispatch(group, monkeypatch)
    first = await next_event(events, "run.start", agentId="ag_orchestrator")
    await next_event(events, "run.end", runId=first["runId"])
    owner = lead(url, first["runId"])
    owner.step_id = "follow"
    with db_tx() as db:
        db.execute("UPDATE delegated_tasks SET worktree_path=?,worktree_branch='topic'", (str(tmp_path),))
    args = {"taskId": task["taskId"], "message": "Explain", "outputSchema": {"type": "object"}}
    sent = await tool_registry.execute("send_to_agent", args, owner)
    assert sent.ok, sent.error
    again = await tool_registry.execute("send_to_agent", args, owner)
    assert again.value["targetRunId"] == sent.value["targetRunId"]
    wake = await next_event(events, "run.start", agentId="ag_orchestrator")
    await next_event(events, "run.end", runId=wake["runId"])
    assert len(worker.inputs) == 2
    inp = worker.inputs[-1]
    assert inp.workspace_path == str(tmp_path)
    assert inp.history == [{"role": "user", "content": "Inspect"},
                           {"role": "assistant", "content": "Result for Inspect"}]
    assert inp.prompt.startswith("[AgentHub: this message was sent by agent ")
    assert "submit_output" in inp.prompt
    with db_read() as db:
        row = db.execute("""SELECT t.*,r.parent_queue_run_id,r.delegate_scope FROM delegated_tasks t
                            JOIN agent_runs r ON r.id=t.child_run_id WHERE t.id=?""", (sent.value["taskId"],)).fetchone()
        assert row["root_task_id"] == task["taskId"] and row["worktree_branch"] == "topic"
        assert row["parent_queue_run_id"] == task["childRunId"]
        assert row["delegate_scope"] == "delegate:" + task["childRunId"]
        assert row["status"] == "complete" and row["parent_run_id"] == owner.run_id


async def test_peer_queue_and_idle_without_delegation(group, monkeypatch):
    release = asyncio.Event()

    async def wait(_):
        await release.wait()

    owner, task, worker = await dispatch(group, monkeypatch, wait)
    args = {"runId": task["childRunId"], "message": "check"}
    assert not (await tool_registry.execute("send_to_agent", dict(args, runId=owner.run_id), owner)).ok
    queued = await tool_registry.execute("send_to_agent", args, owner)
    assert queued.ok and queued.value["action"] == "queued"
    release.set()
    events = group[2]
    peer = await next_event(events, "run.start", agentId="ag_pm")
    await next_event(events, "run.end", runId=peer["runId"])
    assert "not by the user." in worker.inputs[-1].prompt
    idle = await tool_registry.execute("send_to_agent", args, owner)
    assert idle.ok and idle.value["action"] == "started"
    await next_event(events, "run.end", runId=idle.value["targetRunId"])
    with db_read() as db:
        assert db.execute("SELECT COUNT(*) FROM delegated_tasks").fetchone()[0] == 1


async def test_cross_conversation_ceiling(group, monkeypatch):
    client, url, events = group
    install_adapters(monkeypatch, ["first", "second"])
    owner = lead(url, (await send(client, url))["runIds"][0])
    await next_event(events, "run.end", runId=owner.run_id)
    other = (await client.post("/api/conversations", json={
        "mode": "group", "agentIds": ["ag_orchestrator", "ag_pm"]})).json()["conversation"]["id"]
    target = (await send(client, "/api/conversations/" + other))["runIds"][0]
    await next_event(events, "run.end", runId=target)
    args = {"runId": target, "message": "hello"}
    assert not (await tool_registry.execute("send_to_agent", args, owner)).ok
    update_app_settings({"allowCrossConversationWrite": True})
    with db_tx() as db:
        db.execute("UPDATE conversations SET approval_mode='full' WHERE id=?", (other,))
    denied = await tool_registry.execute("send_to_agent", args, owner)
    assert denied.error == "Cannot send to a higher-privilege run"


@pytest.mark.parametrize("human", [True, False])
async def test_question_reactor_and_resume(group, monkeypatch, human):
    _, url, events = group
    release = asyncio.Event()
    answers = []

    async def ask(_):
        await release.wait()
        runtime = DurableRuntime(task["childRunId"], owner.conversation_id)
        answers.append(runtime.signal("question", "ask_user", {"agentId": "ag_pm", "questions": [
            {"header": "Style", "question": "Case?", "options": [{"label": "camel"}, {"label": "snake"}]}
        ]}))

    owner, task, worker = await dispatch(group, monkeypatch, ask)
    release.set()
    question = (await next_event(events, "ask_user.pending"))["pendingQuestion"]
    qid = question["id"]
    await next_event(events, "run.queue.updated", runId=owner.run_id)
    if human:
        from app.runner.agent_runner import agent_runner
        agent_runner.resume_signal(answer_question(owner.conversation_id, qid, {"Case?": {"selectedLabels": ["camel"]}}))
    else:
        wake = await next_event(events, "run.start", agentId="ag_orchestrator")
        owner = lead(url, wake["runId"])
        listing = await tool_registry.execute("list_pending_requests", {"taskId": task["taskId"]}, owner)
        assert listing.value["requests"][0]["requestId"] == qid
        args = {"requestId": qid, "answers": {"Case?": "camel"}}
        denied = await tool_registry.execute("respond_pending_request", args, lead(url, task["childRunId"]))
        assert not denied.ok
        result = await tool_registry.execute("respond_pending_request", args, owner)
        assert result.ok, result.error
    resolved = await next_event(events, "ask_user.resolved", pendingId=qid)
    assert (resolved.get("answeredBy") == "agent") == (not human)
    assert (await next_event(events, "run.end", runId=task["childRunId"]))["status"] == "complete"
    assert answers[0]["answers"]["Case?"]["selectedLabels"] == ["camel"]
    with db_read() as db:
        status = db.execute("SELECT status FROM run_message_queue WHERE request_id=?", ("child-question:" + qid,)).fetchone()
        assert status[0] == ("cancelled" if human else "consumed")


@pytest.mark.parametrize("tool", ["bash", "fs_write"])
async def test_cannot_approve_permissions(group, monkeypatch, tool):
    release = asyncio.Event()

    async def wait(_):
        await release.wait()

    owner, task, _ = await dispatch(group, monkeypatch, wait)
    with db_tx() as db:
        db.execute("""INSERT INTO run_signals(id,run_id,step_id,kind,signal_key,status,payload_json,created_at)
                    VALUES('req',?,'step','tool_approval','key','pending',json_object('toolName',?),1)""",
                   (task["childRunId"], tool))
    result = await tool_registry.execute("respond_pending_request", {"requestId": "req", "answers": {}}, owner)
    assert result.error == "Agents cannot approve permission requests; only the user can."
    release.set()


async def test_sync_follow_up_returns_result_without_new_wake(group, monkeypatch):
    _, url, events = group
    owner, task, _ = await dispatch(group, monkeypatch)
    wake = await next_event(events, "run.start", agentId="ag_orchestrator")
    await next_event(events, "run.end", runId=wake["runId"])
    args = {"taskId": task["taskId"], "message": "Clarify", "deliveryMode": "sync"}
    result = await tool_registry.execute("send_to_agent", args, lead(url, wake["runId"]))
    assert result.ok and result.value["status"] == "complete"
    assert "Clarify" in result.value["summary"] and "next" not in result.value
    with db_read() as db:
        assert db.execute("SELECT delivery_status FROM delegated_tasks WHERE id=?",
                          (result.value["taskId"],)).fetchone()[0] == "acknowledged"


async def test_memory_question_and_steering(group, monkeypatch):
    from app.services.pending_stores import pending_questions

    release = asyncio.Event()

    async def wait(_):
        await release.wait()

    owner, task, _ = await dispatch(group, monkeypatch, wait)
    child = task["childRunId"]
    try:
        args = {"taskId": task["taskId"], "message": "Change direction", "mode": "steer"}
        result = await tool_registry.execute("send_to_agent", args, owner)
        assert result.ok and result.value["action"] == "steered"
        with db_read() as db:
            text = db.execute("SELECT content FROM run_message_queue WHERE run_id=? AND mode='steer'",
                              (child,)).fetchone()[0]
            assert owner.run_id in text and text.endswith("Change direction")
        rec, future = pending_questions.register(conversation_id=owner.conversation_id, run_id=child,
            agent_id="ag_pm", questions=[{"header": "Format", "question": "Which?", "multiSelect": True,
                                        "options": [{"label": "A"}, {"label": "B"}]}])
        args = {"requestId": rec["id"], "answers": {"Which?": ["A", "B"]}, "note": "Both"}
        result = await tool_registry.execute("respond_pending_request", args, owner)
        assert result.ok and (await future)["Which?"] == {"selectedLabels": ["A", "B"], "freeformNote": "Both"}
    finally:
        release.set()


async def test_ask_mode_rejects_peer_send_before_delivery(group, monkeypatch):
    client, url, events = group
    install_adapters(monkeypatch, ["Ready"])
    target = (await send(client, url))["runIds"][0]
    await next_event(events, "run.end", runId=target)
    model, _ = install_adapters(monkeypatch, [
        [{"toolName": "send_to_agent", "args": {"runId": target, "message": "Follow up"}}], "Rejected",
    ])
    sender = (await send(client, url))["runIds"][0]
    approval = (await next_event(events, "tool.approval.pending"))["approval"]
    assert approval["toolName"] == "send_to_agent"
    response = await client.post(f"{url}/pending-approvals/{approval['id']}", json={"action": "reject"})
    assert response.status_code == 200
    await next_event(events, "run.end", runId=sender)
    assert "rejected" in model.tool_results(1)[0]["error"]
    with db_read() as db:
        assert not db.execute("SELECT 1 FROM agent_runs WHERE parent_queue_run_id=?", (target,)).fetchone()
