from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.db.client import close_db, db_read, db_tx, init_db
from app.db.bootstrap import DDL, bootstrap_database
from app.adapters.custom_adapter import CustomAgentAdapter
from app.adapters.claude_code_adapter import anthropic_messages
from app.adapters.registry import adapter_registry
from app.runner.agent_runner import agent_runner
from app.runner.durable_runtime import DurableRuntime
from app.runner.guardrails import INTERRUPTED_TOOL, sanitize_messages_for_provider
from app.services.fs_service import get_workspace_for_conversation
from app.services.hitl_approval import DecisionRequest, baseline, deliver_callback, requires_bash_approval, resolve_approval
from app.services import hitl_approval
from app.tools.registry import tool_registry
from app.tools.types import ToolResult
from test_orchestration_graph import group, install_adapters, next_event, send


def test_sanitizer_keeps_matched_results_and_repairs_in_place():
    messages = [
        {"role": "tool", "tool_call_id": "orphan", "content": "ignore"},
        {"role": "assistant", "tool_calls": [{"id": None}, {"id": "lost"}]},
        {"role": "tool", "tool_call_id": " ", "content": "keep"},
        {"role": "user", "content": "new instruction"},
    ]
    original = json.dumps(messages)
    fixed = sanitize_messages_for_provider(messages)
    assert fixed[0]["tool_calls"][0]["id"] == fixed[1]["tool_call_id"] == "synth_tc_1_0"
    assert fixed[1]["content"] == "keep"
    assert fixed[2]["tool_call_id"] == "lost"
    assert json.loads(fixed[2]["content"]) == {"error": INTERRUPTED_TOOL}
    assert fixed[3] == messages[3]
    assert sanitize_messages_for_provider(fixed) == fixed
    assert json.dumps(messages) == original


def test_bootstrap_migrates_approval_modes_only_once():
    with sqlite3.connect(":memory:") as conn:
        conn.execute(DDL[1])
        conn.executemany(
            """INSERT INTO conversations (id, title, mode, agent_ids, fs_write_approval_mode, created_at, updated_at)
               VALUES (?, 'Legacy', 'single', '[]', ?, 0, 0)""",
            [("review", "review"), ("auto", "auto")],
        )
        bootstrap_database(conn)
        assert dict(conn.execute("SELECT id, approval_mode FROM conversations")) == {"review": "ask", "auto": "full"}
        conn.execute("UPDATE conversations SET approval_mode = 'auto' WHERE id = 'auto'")
        bootstrap_database(conn)
        assert dict(conn.execute("SELECT id, approval_mode FROM conversations"))["auto"] == "auto"


def call(name, **args):
    return {"toolName": name, "args": args}


@pytest.mark.asyncio
async def test_model_interrupt_preserves_partial_reply_and_completed_tool_context(group, monkeypatch):
    client, url, events = group
    model, _ = install_adapters(monkeypatch, [[call("fs_list", path=".")], "Reply to the new message"])
    create = model.create
    closed = asyncio.Event()

    async def slow_second_turn(**kwargs):
        if len(model.requests) != 1:
            return await create(**kwargs)
        model.requests.append(deepcopy(kwargs))

        async def stream():
            try:
                for text in ("Partial", " reply"):
                    delta = SimpleNamespace(content=text, tool_calls=[])
                    yield SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)])
                await asyncio.Future()
            finally:
                closed.set()

        return stream()

    monkeypatch.setattr(model, "create", slow_second_turn)
    run_id = (await send(client, url))["runIds"][0]
    partial = await next_event(events, "part.delta", delta={"type": "text.append", "text": " reply"})
    snapshot = (await client.get(f"{url}/runs")).json()
    assert snapshot["runs"][0]["phase"] == "model"
    body = {"mode": "interrupt", "content": "Change the question", "requestId": "retry-interrupt"}
    path = f"{url}/runs/{run_id}/queue"
    response = (await client.post(path, json=body)).json()
    assert response["action"] == "interrupted"
    assert (await client.post(path, json=body)).json() == response
    await asyncio.wait_for(closed.wait(), timeout=2)
    assert (await next_event(events, "run.end", runId=run_id))["status"] == "aborted"
    await next_event(events, "run.end", runId=response["runId"])
    messages = (await client.get(f"{url}/messages")).json()["messages"]
    interrupted = next(message for message in messages if message["id"] == partial["messageId"])
    assert interrupted["status"] == "aborted"
    assert interrupted["parts"] == [{"type": "text", "content": "Partial reply"}]
    assert [(m["role"], m["content"]) for m in model.requests[-1]["messages"][-2:]] == [
        ("assistant", "Partial reply"), ("user", "Change the question"),
    ]
    assert any(m["role"] == "tool" for m in model.requests[-1]["messages"])
    assert sum(message["id"] == response["message"]["id"] for message in messages) == 1


@pytest.mark.asyncio
async def test_interrupt_during_tool_execution_becomes_follow_up(group, monkeypatch):
    client, url, events = group
    await client.patch(url, json={"approvalMode": "full"})
    model, _ = install_adapters(monkeypatch, [
        [call("fs_write", path="written.txt", content="keep working")], "Original done", "Follow-up done",
    ])
    entered = asyncio.Event()
    release = asyncio.Event()

    async def running_tool(args, ctx):
        entered.set()
        await release.wait()
        assert not ctx.abort_event.is_set()
        return ToolResult(True, value={"written": True})

    monkeypatch.setattr(tool_registry._tools["fs_write"], "handler", running_tool)
    run_id = (await send(client, url))["runIds"][0]
    await asyncio.wait_for(entered.wait(), timeout=2)
    try:
        assert (await client.get(f"{url}/runs")).json()["runs"][0]["phase"] == "tool"
        body = {"mode": "interrupt", "content": "Wait until finished", "requestId": "tool-boundary-race"}
        path = f"{url}/runs/{run_id}/queue"
        response = (await client.post(path, json=body)).json()
        assert response["action"] == "queued" and response["item"]["mode"] == "follow_up"
        assert (await client.post(path, json=body)).json() == response
    finally:
        release.set()
    assert (await next_event(events, "run.end", runId=run_id))["status"] == "complete"
    follow = await next_event(events, "run.start")
    await next_event(events, "run.end", runId=follow["runId"])
    assert model.requests[-1]["messages"][-1]["content"] == "Wait until finished"


@pytest.mark.asyncio
async def test_interrupt_at_approval_keeps_signal_pending(group, monkeypatch):
    client, url, events = group
    install_adapters(monkeypatch, [[call("fs_write", path="approval.txt", content="await approval")]])
    run_id = (await send(client, url))["runIds"][0]
    approval = (await next_event(events, "tool.approval.pending"))["approval"]
    response = (await client.post(f"{url}/runs/{run_id}/queue", json={
        "mode": "interrupt", "content": "Keep the pending approval",
    })).json()
    assert response["action"] == "queued" and response["item"]["mode"] == "follow_up"
    restored = (await client.get(f"{url}/pending-approvals")).json()["approvals"]
    assert [item["id"] for item in restored] == [approval["id"]]
    assert (await client.get(f"{url}/runs")).json()["runs"][0]["state"] == "waiting_signal"
    await client.post(f"/api/runs/{run_id}/abort")


@pytest.mark.parametrize("arguments", ["null", "[]", "{malformed", 3, None])
def test_anthropic_tool_input_is_always_an_object(arguments):
    messages = [{"role": "assistant", "tool_calls": [
        {"id": "call-1", "function": {"name": "fs_read", "arguments": arguments}},
    ]}]
    assert anthropic_messages(messages)[0]["content"][0]["input"] == {}


@pytest.mark.parametrize(("command", "expected"), [
    ("npx some-package", True), ("chmod 600 local.txt", True), ("chown owner local.txt", True),
    ("find . -type f -delete", True), ("git -C project checkout .", True),
    ('& "C:\\tools\\pnpm.cmd" --silent install', True),
    ("docker --context default build .", True), ("docker run local", True), ("docker exec local pwd", True),
    ("docker network create sample", True), ("docker volume create sample", True),
    ('echo "ri; rm local.txt" && echo --ri', False), ('echo "ri" | Write-Output', False),
    ("echo /a/ri/file", False), ("git checkout main", False), ("docker ps", False),
    ("echo safe # ; rm local.txt", False), (r"echo escaped\; rm local.txt", False),
    ("pnpm --prefix project install", True), ("yarn --version", False),
    ("echo ready\npnpm install", True),
])
def test_bash_classifies_command_positions(command, expected):
    assert requires_bash_approval(command) is expected


@pytest.mark.asyncio
async def test_exact_bash_scope_excludes_timeout(group):
    _, url, _ = group
    conversation = url.rsplit("/", 1)[-1]
    short, *_ = baseline(conversation, "bash", {"command": " echo ready ", "timeoutMs": 500})
    long, *_ = baseline(conversation, "bash", {"command": "echo ready", "timeoutMs": 1000})
    other, *_ = baseline(conversation, "bash", {"command": "echo different", "timeoutMs": 500})
    assert short == long and short != other


@pytest.mark.asyncio
async def test_declined_delegate_consumes_the_turn_and_revise_persists_feedback(group, monkeypatch):
    client, url, events = group
    model, worker = install_adapters(monkeypatch, [
        [call("delegate_task", agentId="ag_pm", task="First"), call("delegate_task", agentId="ag_pm", task="Second")],
        "Updated response",
    ])
    run = (await send(client, url))["runIds"][0]
    pending = (await next_event(events, "tool.approval.pending"))["approval"]
    revision = await client.post(f"{url}/pending-dispatch-plans/{pending['id']}", json={
        "action": "revise", "feedback": "Check only the backend",
    })
    assert revision.status_code == 200
    duplicate = await client.post(f"{url}/pending-dispatch-plans/{pending['id']}", json={
        "action": "revise", "feedback": "This duplicate should not appear",
    })
    assert duplicate.status_code == 200
    message_event = await next_event(events, "message.added")
    assert message_event["message"]["parts"] == [{"type": "text", "content": "Check only the backend"}]
    messages = (await client.get(f"{url}/messages")).json()["messages"]
    assert any(m["role"] == "user" and m["parts"] == [{"type": "text", "content": "Check only the backend"}] for m in messages)
    assert "This duplicate should not appear" not in json.dumps(messages)
    await next_event(events, "run.end", runId=run)
    assert "once per model response" in model.tool_results(1)[1]["error"]
    assert worker.inputs == []


@pytest.mark.asyncio
async def test_cascading_abort_cannot_resume_suspended_parent(group, monkeypatch):
    client, url, events = group
    await client.patch(url, json={"approvalMode": "full"})
    with db_tx() as conn:
        conn.execute("UPDATE agents SET tool_names = '[\"bash\"]' WHERE id = 'ag_pm'")
    model, _ = install_adapters(monkeypatch, [
        [call("delegate_task", agentId="ag_pm", task="Wait for a decision")],
        [call("bash", command="pnpm install")],
    ])
    monkeypatch.setattr(adapter_registry, "get_adapter", lambda _: CustomAgentAdapter())
    run = (await send(client, url))["runIds"][0]
    child_approval = (await next_event(events, "tool.approval.pending"))["approval"]
    child_id = child_approval["runId"]
    await next_event(events, "run.state", runId=child_id, state="waiting_signal")
    async with asyncio.timeout(2):
        while run in agent_runner._tasks or child_id in agent_runner._tasks:
            await asyncio.sleep(0)
    assert (await client.post(f"/api/runs/{run}/abort")).status_code == 200
    assert run not in agent_runner._tasks
    with db_read() as conn:
        assert conn.execute("SELECT state FROM agent_runs WHERE id = ?", (run,)).fetchone()[0] == "aborted"
        assert conn.execute("SELECT state FROM agent_runs WHERE id = ?", (child_id,)).fetchone()[0] == "aborted"
    assert len(model.requests) == 2


@pytest.mark.asyncio
async def test_child_settlement_during_registration_does_not_strand_parent(group, monkeypatch):
    client, url, events = group
    await client.patch(url, json={"approvalMode": "full"})
    model, _ = install_adapters(monkeypatch, [
        [call("delegate_task", agentId="ag_pm", task="Fast result")], "Parent got the result",
    ])
    register = DurableRuntime.signal

    def finish_child_first(runtime, step_id, kind, request, *args, **kwargs):
        if kind == "child_run_settled":
            with db_tx() as conn:
                conn.execute("UPDATE agent_runs SET state = 'complete', status = 'complete' WHERE id = ?", (request["childRunId"],))
            hitl_approval.notify_child_settled(runtime.conversation_id, request["childRunId"], runtime.run_id)
        return register(runtime, step_id, kind, request, *args, **kwargs)

    monkeypatch.setattr(DurableRuntime, "signal", finish_child_first)
    run = (await send(client, url))["runIds"][0]
    assert (await next_event(events, "run.end", runId=run))["status"] == "complete"
    assert model.tool_results(1)[0]["status"] == "complete"


@pytest.mark.asyncio
async def test_deleting_conversation_cancels_inflight_model(group, monkeypatch):
    client, url, events = group
    model, _ = install_adapters(monkeypatch, [])
    started = asyncio.Event()
    finished = asyncio.Event()

    async def blocked_request(**kwargs):
        started.set()
        try:
            await asyncio.Future()
        finally:
            finished.set()

    monkeypatch.setattr(model, "create", blocked_request)
    run = (await send(client, url))["runIds"][0]
    await asyncio.wait_for(started.wait(), timeout=2)
    assert (await client.delete(url)).status_code == 200
    assert (await next_event(events, "run.end", runId=run))["status"] == "aborted"
    await asyncio.wait_for(finished.wait(), timeout=2)


@pytest.mark.asyncio
async def test_loop_capping_strips_unexecuted_calls(group, monkeypatch):
    client, url, events = group
    await client.patch(url, json={"approvalMode": "full"})
    repeated = call("fs_read", path="missing.txt")
    model, _ = install_adapters(monkeypatch, [
        *[[repeated] for _ in range(4)],
        [repeated, call("fs_write", path="must-not-exist.txt", content="skipped")],
        "Loop summarized",
    ])
    run = (await send(client, url))["runIds"][0]
    await next_event(events, "run.guardrail", kind="loop_warn")
    await next_event(events, "run.guardrail", kind="loop_capped")
    assert (await next_event(events, "run.end", runId=run))["stopReason"] == "loop_capped"
    assert "tools" not in model.requests[-1]
    assert "must-not-exist.txt" not in json.dumps(model.requests[-1])
    assert model.requests[-1]["messages"][-1]["role"] == "user"
    workspace = get_workspace_for_conversation(url.rsplit("/", 1)[-1])
    assert not (Path(workspace["rootPath"]) / "must-not-exist.txt").exists()


@pytest.mark.asyncio
async def test_budget_warns_once_and_soft_lands_without_more_tools(group, monkeypatch):
    client, url, events = group
    await client.patch(url, json={"approvalMode": "full", "runTokenBudget": 150})
    model, _ = install_adapters(monkeypatch, [
        [call("fs_list", path=".")],
        [call("fs_write", path="blocked.txt", content="skipped")],
        "Budget summarized",
    ])
    run = (await send(client, url))["runIds"][0]
    await next_event(events, "run.guardrail", kind="budget_warn")
    await next_event(events, "run.guardrail", kind="budget_capped")
    assert (await next_event(events, "run.end", runId=run))["stopReason"] == "budget_capped"
    assert "80%" in model.requests[1]["messages"][-1]["content"]
    assert "tools" not in model.requests[-1]
    assert "blocked.txt" not in json.dumps(model.requests[-1])
    with db_read() as conn:
        row = conn.execute("SELECT checkpoint_json FROM agent_runs WHERE id = ?", (run,)).fetchone()
    assert json.loads(row[0])["budget"]["input"] == 300


@pytest.mark.asyncio
async def test_restart_restores_approval_and_steering_before_followup(group, monkeypatch, exported_spans):
    client, url, events = group
    model, _ = install_adapters(monkeypatch, [
        [call("fs_write", path="draft.txt", content="before")],
        "Steered root result",
        "Follow-up result",
    ])
    run = (await send(client, url))["runIds"][0]
    approval = (await next_event(events, "tool.approval.pending"))["approval"]
    queue = f"{url}/runs/{run}/queue"
    body = {"mode": "steer", "content": "Steer this work", "requestId": "same-steering"}
    first = (await client.post(queue, json=body)).json()
    assert (await client.post(queue, json=body)).json() == first
    await client.post(queue, json={"mode": "follow_up", "content": "Follow this work"})
    await agent_runner.shutdown()
    close_db()
    init_db()
    agent_runner.recover()
    assert run not in agent_runner._tasks
    assert (await client.get(f"{url}/pending-approvals")).json()["approvals"][0]["id"] == approval["id"]
    path = f"{url}/pending-approvals/{approval['id']}"
    assert (await client.post(path, json={"action": "approve", "editedArgs": {"path": "../escape", "content": "bad"}})).status_code == 422
    decision = {"action": "approve", "editedArgs": {"path": "draft.txt", "content": "after"}, "rememberScope": "exact"}
    assert (await client.post(path, json=decision)).status_code == 200
    assert (await client.post(path, json=decision)).status_code == 200
    await next_event(events, "run.end", runId=run)
    follow = await next_event(events, "run.start")
    assert follow["runId"] != run
    await next_event(events, "run.end", runId=follow["runId"])
    assert [message["role"] for message in model.requests[1]["messages"]][-2:] == ["tool", "user"]
    assert model.requests[1]["messages"][-1]["content"] == "Steer this work"
    calls = next(m["tool_calls"] for m in model.requests[1]["messages"] if m.get("tool_calls"))
    assert json.loads(calls[0]["function"]["arguments"]) == decision["editedArgs"]
    saved_messages = (await client.get(f"{url}/messages")).json()["messages"]
    saved_calls = [part for msg in saved_messages if msg["id"] == approval["messageId"]
                   for part in msg["parts"] if part["type"] == "tool_use"]
    assert [part["args"] for part in saved_calls] == [decision["editedArgs"]]
    assert model.requests[2]["messages"][-1]["content"] == "Follow this work"
    workspace = get_workspace_for_conversation(approval["conversationId"])
    assert (Path(workspace["rootPath"]) / "draft.txt").read_text() == "after"
    grant, = (await client.get(f"{url}/approval-grants")).json()["grants"]
    assert (await client.delete(f"{url}/approval-grants/{grant['id']}")).status_code == 200
    phases = [span for span in exported_spans() if span.name == "agenthub.run.phase"]
    root = [span for span in phases if span.attributes["langfuse.observation.metadata.run_id"] == run]
    assert len(root) == 2
    assert root[0].context.trace_id == root[1].context.trace_id
    assert root[0].end_time <= root[1].start_time
    assert root[1].parent.span_id != root[0].context.span_id


@pytest.mark.asyncio
async def test_recovery_skips_unsafe_interrupted_tool(group, monkeypatch):
    client, url, events = group
    model, _ = install_adapters(monkeypatch, [
        [call("fs_write", path="do-not-repeat.txt", content="never replay")],
        "Recovered from interruption",
    ])
    run = (await send(client, url))["runIds"][0]
    approval = (await next_event(events, "tool.approval.pending"))["approval"]
    await agent_runner.shutdown()
    conversation = approval["conversationId"]
    resolve_approval(conversation, approval["id"], DecisionRequest(action="approve"))
    runtime = DurableRuntime(run, conversation)
    runtime.start_tool("tool:0:0", "call-1-0", "unsafe")
    with db_tx() as conn:
        conn.execute("UPDATE agent_runs SET state = 'running' WHERE id = ?", (run,))
    agent_runner.recover()
    assert (await next_event(events, "run.end", runId=run))["status"] == "interrupted"
    await client.post(f"{url}/runs/{run}/resume")
    assert (await next_event(events, "run.end", runId=run))["status"] == "complete"
    assert model.tool_results(1) == [{"error": INTERRUPTED_TOOL}]
    workspace = get_workspace_for_conversation(conversation)
    assert not (Path(workspace["rootPath"]) / "do-not-repeat.txt").exists()


@pytest.mark.asyncio
async def test_early_signal_and_abort_return_queued_draft(group, monkeypatch):
    client, url, events = group
    install_adapters(monkeypatch, [[call("fs_write", path="waiting.txt", content="test")]])
    run = (await send(client, url))["runIds"][0]
    approval = (await next_event(events, "tool.approval.pending"))["approval"]
    runtime = DurableRuntime(run, approval["conversationId"])
    assert deliver_callback(run, "external", {"received": True}) == "delivered"
    assert deliver_callback(run, "external", {"received": False}) == "duplicate"
    assert runtime.signal("external", "external_callback", {}) == {"received": True}
    queue = f"{url}/runs/{run}/queue"
    await client.post(queue, json={"mode": "follow_up", "content": "Return this draft"})
    await client.post(f"/api/runs/{run}/abort")
    assert (await next_event(events, "run.end", runId=run))["status"] == "aborted"
    assert (await client.get(queue)).json()["items"][0]["status"] == "returned"


@pytest.mark.asyncio
async def test_key_bash_command_requires_human_in_full_mode(group, monkeypatch):
    client, url, events = group
    await client.patch(url, json={"approvalMode": "full"})
    model, _ = install_adapters(monkeypatch, [[call("bash", command="pnpm --silent install")], "Did not install"])
    run = (await send(client, url))["runIds"][0]
    approval = (await next_event(events, "tool.approval.pending"))["approval"]
    assert approval["mandatory"] is True
    await client.post(f"{url}/pending-approvals/{approval['id']}", json={"action": "reject"})
    await next_event(events, "run.end", runId=run)
    assert "rejected" in model.tool_results(1)[0]["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [True, False])
async def test_auto_review_is_tool_free_and_fails_closed(group, monkeypatch, exported_spans, allowed):
    client, url, events = group
    await client.patch(url, json={"approvalMode": "auto"})
    await client.patch("/api/settings", json={"guardrailsConfig": {"reviewerModel": "review-model"}})
    monkeypatch.setenv("OPENAI_API_KEY", "review-secret-key")
    prompts = []

    class Reviewer:
        chat = property(lambda self: SimpleNamespace(completions=self))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def create(self, **kwargs):
            prompts.append(kwargs)
            content = '```json\n{"decision":"allow","risk":"low","reason":"explicit intent"}\n```' if allowed else '{"decision":"allow","risk":"low"}'
            return SimpleNamespace(
                model="review-model", choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                usage=SimpleNamespace(model_dump=lambda: {"prompt_tokens": 20, "completion_tokens": 10}),
            )

    monkeypatch.setattr(hitl_approval, "AsyncOpenAI", lambda **_: Reviewer())
    path = "review-output.txt"
    install_adapters(monkeypatch, [[call("fs_write", path=path, content="review-secret-key")], "Reviewed"])
    run = (await send(client, url))["runIds"][0]
    if not allowed:
        approval = (await next_event(events, "tool.approval.pending"))["approval"]
        await client.post(f"{url}/pending-approvals/{approval['id']}", json={"action": "reject"})
    assert (await next_event(events, "run.end", runId=run))["status"] == "complete"
    assert len(prompts) == 1 and "tools" not in prompts[0]
    assert prompts[0]["response_format"] == {"type": "json_object"}
    workspace = get_workspace_for_conversation(url.rsplit("/", 1)[-1])
    assert (Path(workspace["rootPath"]) / path).exists() is allowed
    spans = [span for span in exported_spans() if span.name == "hitl.auto_review"]
    observation, = spans
    assert observation.attributes["langfuse.observation.metadata.budget_excluded"] is True
    assert observation.attributes["langfuse.observation.metadata.fallback_to_ask"] is not allowed
    assert json.loads(observation.attributes["langfuse.observation.usage_details"]) == {"input": 20, "output": 10}
    assert "review-secret-key" not in observation.attributes["langfuse.observation.input"]


@pytest.mark.asyncio
async def test_question_answers_resume_the_durable_step(group, monkeypatch):
    client, url, events = group
    question = {"question": "Which path?", "header": "Path", "options": [{"label": "A"}, {"label": "B"}]}
    model, _ = install_adapters(monkeypatch, [[call("ask_user", questions=[question])], "Selected A"])
    run = (await send(client, url))["runIds"][0]
    pending = (await next_event(events, "ask_user.pending"))["pendingQuestion"]
    path = f"{url}/pending-questions/{pending['id']}"
    assert (await client.post(path, json={"answers": {}})).status_code == 422
    answer = {"Which path?": {"selectedLabels": ["A"]}}
    assert (await client.post(path, json={"answers": answer})).status_code == 200
    assert (await client.post(path, json={"answers": answer})).status_code == 200
    await next_event(events, "run.end", runId=run)
    assert model.tool_results(1) == [{"answers": answer}]


@pytest.mark.asyncio
async def test_delegated_usage_caps_root_and_keeps_the_child_result(group, monkeypatch):
    client, url, events = group
    await client.patch(url, json={"approvalMode": "full", "runTokenBudget": 200})
    model, _ = install_adapters(monkeypatch, [
        [call("delegate_task", agentId="ag_pm", task="Inspect the workspace")],
        [call("fs_write", path="not-allowed.txt", content="budget reached")],
        "Child summary",
        "Root summary",
    ])
    monkeypatch.setattr(adapter_registry, "get_adapter", lambda _: CustomAgentAdapter())
    run = (await send(client, url))["runIds"][0]
    await next_event(events, "run.guardrail", kind="budget_capped", runId=run)
    assert (await next_event(events, "run.end", runId=run))["stopReason"] == "budget_capped"
    assert model.tool_results(3)[0]["summary"] == "Child summary"
    assert "tools" not in model.requests[-1]
    with db_read() as conn:
        checkpoint = conn.execute("SELECT checkpoint_json FROM agent_runs WHERE id = ?", (run,)).fetchone()
    assert json.loads(checkpoint[0])["budget"]["child"] == 240
