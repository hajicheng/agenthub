from __future__ import annotations

import asyncio
import json
import time

from app.adapters.mock_adapter import MockAdapter
from app.config import get_bots_root
from app.db.client import db_read, db_tx
from app.runner.agent_runner import agent_runner
from app.services import bot_files, bot_identity
from app.services.event_bus import event_bus
from app.workflow import repository as repo
from tests.test_conversation_bots import save
from tests.test_workflows import client, edge, node, wait_for_run


def _wait_complete_messages(client, conv_id: str, expected_count: int, timeout: float = 10.0) -> list[dict]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        msgs = client.get(f"/api/conversations/{conv_id}/messages").json()["messages"]
        if len(msgs) >= expected_count and all(m["status"] != "streaming" for m in msgs):
            return msgs
        time.sleep(0.05)
    return client.get(f"/api/conversations/{conv_id}/messages").json()["messages"]


def test_shared_agent_two_bots_isolation_and_ordinary_chat_unaffected(client, monkeypatch):
    seen = {}
    original = MockAdapter.stream

    async def capture(self, inp, abort_event):
        seen.setdefault(inp.conversation_id, []).append(inp)
        async for ev in original(self, inp, abort_event):
            yield ev

    monkeypatch.setattr(MockAdapter, "stream", capture)

    review = client.post("/api/bots", json={
        "name": "review",
        "purpose": "只做代码审查，按风险排序",
        "agentId": "ag_frontend",
        "modelId": "review-model",
    }).json()
    writer = client.post("/api/bots", json={
        "name": "writer",
        "purpose": "撰写清晰的技术文档",
        "agentId": "ag_frontend",
        "modelId": "writer-model",
    }).json()
    ordinary = client.post("/api/conversations", json={"mode": "single", "agentIds": ["ag_frontend"]}).json()["conversation"]

    # Add memory to review only
    mem_res = client.put(f"/api/bots/{review['botId']}/memory", json={
        "expectedRevision": review["bot"]["revision"],
        "content": "- 用户希望用简体中文交流。\n- 团队将阻塞发布的问题标记为 P0。\n",
    })
    assert mem_res.status_code == 200

    # Open an additional chat for review: empty history, inherits SOUL & MEMORY
    extra = client.post(f"/api/bots/{review['botId']}/chats", json={"title": "支付模块审查"}).json()["conversation"]

    for cid in (review["primaryConversationId"], extra["id"], writer["primaryConversationId"], ordinary["id"]):
        res = client.post(f"/api/conversations/{cid}/messages", json={"content": "检查一下"})
        assert res.status_code == 202, res.text
        _wait_complete_messages(client, cid, 2)

    rev_inp = seen[extra["id"]][0]
    wri_inp = seen[writer["primaryConversationId"]][0]
    ord_inp = seen[ordinary["id"]][0]

    assert "只做代码审查，按风险排序" in rev_inp.system_prompt
    assert "团队将阻塞发布的问题标记为 P0" in rev_inp.system_prompt
    assert rev_inp.model_id == "review-model"
    assert rev_inp.history == []

    assert "撰写清晰的技术文档" in wri_inp.system_prompt
    assert "团队将阻塞发布的问题标记为 P0" not in wri_inp.system_prompt
    assert wri_inp.model_id == "writer-model"

    assert "<bot_identity>" not in ord_inp.system_prompt
    assert "<bot_memory>" not in ord_inp.system_prompt
    assert ord_inp.bot_context is None


def test_group_rename_historical_attribution_and_zero_partial_dispatch(client):
    b1 = client.post("/api/bots", json={"name": "review", "purpose": "审查", "agentId": "ag_frontend"}).json()
    b2 = client.post("/api/bots", json={"name": "writer", "purpose": "写作", "agentId": "ag_frontend"}).json()
    grp = client.post("/api/conversations/bot-groups", json={
        "title": "发布检查",
        "botIds": [b1["botId"], b2["botId"]],
        "defaultBotId": b1["botId"],
    }).json()["conversation"]

    # Send message before rename
    r1 = client.post(f"/api/conversations/{grp['id']}/messages", json={"content": "@review 检查 v1"})
    assert r1.status_code == 202
    msgs1 = _wait_complete_messages(client, grp["id"], 2)
    agent_msg1 = next(m for m in msgs1 if m["role"] == "agent")
    assert agent_msg1["botId"] == b1["botId"] and agent_msg1["botName"] == "review"

    # Rename review -> 审查员
    upd = client.patch(f"/api/bots/{b1['botId']}", json={"expectedRevision": b1["bot"]["revision"], "name": "审查员"})
    assert upd.status_code == 200

    # Mention by new name works; old message retains original attribution
    r2 = client.post(f"/api/conversations/{grp['id']}/messages", json={"content": "@审查员 检查 v2"})
    assert r2.status_code == 202
    msgs2 = _wait_complete_messages(client, grp["id"], 4)
    agent_msgs = [m for m in msgs2 if m["role"] == "agent"]
    assert agent_msgs[0]["botName"] == "review"
    assert agent_msgs[1]["botName"] == "审查员"

    # Archive writer -> @everyone fails before persisting user message (zero partial dispatch)
    arch = client.patch(f"/api/bots/{b2['botId']}", json={"expectedRevision": b2["bot"]["revision"], "state": "archived"})
    assert arch.status_code == 200
    before_count = len(msgs2)
    r3 = client.post(f"/api/conversations/{grp['id']}/messages", json={"content": "@everyone 全体检查"})
    assert r3.status_code == 400
    after_msgs = client.get(f"/api/conversations/{grp['id']}/messages").json()["messages"]
    assert len(after_msgs) == before_count


def test_workflow_freezes_identity_mid_run_and_isolates_memory_grants(client, monkeypatch):
    seen_prompts: list[tuple[str, str]] = []
    original = MockAdapter.stream
    edited_mid_run = {"done": False}

    b1 = client.post("/api/bots", json={"name": "review", "purpose": "初版审查职责", "agentId": "ag_frontend"}).json()
    b2 = client.post("/api/bots", json={"name": "writer", "purpose": "写作职责", "agentId": "ag_frontend"}).json()
    mem = client.put(f"/api/bots/{b1['botId']}/memory", json={
        "expectedRevision": b1["bot"]["revision"],
        "content": "- 团队将阻塞发布的问题标记为 P0。\n",
    }).json()
    assert mem["revision"] == 2

    grp = client.post("/api/conversations/bot-groups", json={
        "title": "发布检查群",
        "botIds": [b1["botId"], b2["botId"]],
    }).json()["conversation"]

    # Grant memory to group chat ONLY — must NOT leak to workflow node referencing the same group!
    g_grant = client.put(f"/api/bots/{b1['botId']}/memory-grants", json={
        "scopeKind": "group_chat", "scopeId": grp["id"], "nodeId": "", "allowed": True,
    })
    assert g_grant.status_code == 200

    # Invalid scope returns 403
    bad_grant = client.put(f"/api/bots/{b2['botId']}/memory-grants", json={
        "scopeKind": "workflow_node", "scopeId": "nonexistent", "nodeId": "n1", "allowed": True,
    })
    assert bad_grant.status_code == 403

    wf = save(
        client,
        "wf_freeze",
        [
            node("step1", "bot", botId=b2["botId"], targetKind="bot"),
            node("step2", "bot", botId=b1["botId"], targetKind="bot"),
            node("team", "bot", botId=grp["id"], targetKind="group"),
            node("out", "output"),
        ],
        [edge("step1", "step2"), edge("step2", "team"), edge("team", "out")],
    )

    async def intercept(self, inp, abort_event):
        seen_prompts.append((inp.session_scope_key, inp.system_prompt))
        # While step1 (writer) is running, update review's SOUL.md!
        if not edited_mid_run["done"] and "写作职责" in inp.system_prompt:
            edited_mid_run["done"] = True
            with db_tx() as conn:
                bot_files.commit_managed_file(conn, b1["botId"], "soul", "新版按风险排序职责", 2)
        async for ev in original(self, inp, abort_event):
            yield ev

    monkeypatch.setattr(MockAdapter, "stream", intercept)

    # Run 1: step2 and team MUST still see "初版审查职责" (frozen at root start) and NO memory (not granted on node)
    r1 = client.post("/api/workflows/wf_freeze/runs", json={"idempotencyKey": "freeze-1", "input": {"text": "check"}})
    assert r1.status_code == 201, r1.text
    wait_for_run(client, "wf_freeze", r1.json()["runId"], "completed", timeout=20)
    review_run1_prompts = [p for scope, p in seen_prompts if b1["botId"] in scope]
    assert len(review_run1_prompts) == 2
    assert all("初版审查职责" in p and "新版按风险排序职责" not in p for p in review_run1_prompts)
    assert all("阻塞发布的问题标记为 P0" not in p for p in review_run1_prompts)

    # Grant memory ONLY to step2 node (NOT team node), then Run 2
    n_grant = client.put(f"/api/bots/{b1['botId']}/memory-grants", json={
        "scopeKind": "workflow_node", "scopeId": "wf_freeze", "nodeId": "step2", "allowed": True,
    })
    assert n_grant.status_code == 200
    seen_prompts.clear()
    r2 = client.post("/api/workflows/wf_freeze/runs", json={"idempotencyKey": "freeze-2", "input": {"text": "check2"}})
    wait_for_run(client, "wf_freeze", r2.json()["runId"], "completed", timeout=20)
    step2_prompt = next(p for scope, p in seen_prompts if "step2" in scope)
    team_review_prompt = next(p for scope, p in seen_prompts if "team" in scope and b1["botId"] in scope)
    assert "新版按风险排序职责" in step2_prompt
    assert "阻塞发布的问题标记为 P0" in step2_prompt
    assert "新版按风险排序职责" in team_review_prompt
    assert "阻塞发布的问题标记为 P0" not in team_review_prompt

    # Duplicating workflow does NOT inherit memory grants
    dup = repo.duplicate_workflow("wf_freeze", "Copy", None)
    assert client.get(f"/api/bots/memory-grants?scopeKind=workflow_node&scopeId={dup['id']}&nodeId=step2").json()["grants"] == []

    # Switching node botId revokes node's memory grants
    current_wf = repo.get_workflow("wf_freeze")
    step2_node = next(n for n in current_wf["nodes"] if n["id"] == "step2")
    switched = {**step2_node, "data": {**step2_node["data"], "botId": b2["botId"]}}
    from app.workflow.repository import CanvasOp
    repo.update_canvas("wf_freeze", current_wf["revision"], [CanvasOp(kind="node.upsert", id="step2", node=switched)])
    assert client.get("/api/bots/memory-grants?scopeKind=workflow_node&scopeId=wf_freeze&nodeId=step2").json()["grants"] == []


def test_memory_budget_chinese_truncation_and_fixed_soul_overflow_error(client, monkeypatch):
    bot = client.post("/api/bots", json={
        "name": "review",
        "purpose": "你负责代码审查，必须指出所有安全与数据丢失隐患。",
        "agentId": "ag_frontend",
        "modelId": "small-ctx-1k",
    }).json()
    entries = [f"- 规则{i}：" + ("必须核对所有数据库事务边界与错误回滚条件。" * 8) for i in range(1, 15)]
    put = client.put(f"/api/bots/{bot['botId']}/memory", json={
        "expectedRevision": bot["bot"]["revision"],
        "content": "\n".join(entries) + "\n",
    })
    assert put.status_code == 200

    captured = []
    original = MockAdapter.stream

    async def capture(self, inp, abort_event):
        captured.append(inp)
        async for ev in original(self, inp, abort_event):
            yield ev

    monkeypatch.setattr(MockAdapter, "stream", capture)
    # Tight context window that fits base agent prompt + SOUL + a few intact memory entries, omitting the rest
    monkeypatch.setenv("AGENTHUB_MODEL_CONTEXT_WINDOW", "2400")
    res = client.post(f"/api/conversations/{bot['primaryConversationId']}/messages", json={"content": "检查提交"})
    assert res.status_code == 202
    _wait_complete_messages(client, bot["primaryConversationId"], 2)
    assert captured
    prompt_sent = captured[0].system_prompt
    assert "规则1：" in prompt_sent
    assert "规则14：" not in prompt_sent  # later entries omitted cleanly without splitting mid-entry
    with db_read() as db:
        audit = db.execute("SELECT omitted_memory_count, soul_hash, memory_hash FROM bot_run_contexts WHERE bot_id=? ORDER BY created_at DESC LIMIT 1", (bot["botId"],)).fetchone()
    assert audit is not None and audit["omitted_memory_count"] > 0

    # Fixed SOUL + prompt exceeding tiny context window raises explicit error without truncating SOUL
    monkeypatch.setenv("AGENTHUB_MODEL_CONTEXT_WINDOW", "256")
    big_soul = client.put(f"/api/bots/{bot['botId']}/soul", json={
        "expectedRevision": put.json()["revision"],
        "content": "审查规则详情：" + ("严禁跳过事务校验与错误检查。" * 100),
    })
    assert big_soul.status_code == 200
    res2 = client.post(f"/api/conversations/{bot['primaryConversationId']}/messages", json={"content": "继续审查"})
    assert res2.status_code == 202
    msgs = _wait_complete_messages(client, bot["primaryConversationId"], 4)
    err_msg = next(m for m in reversed(msgs) if m["role"] == "agent")
    assert err_msg["status"] == "error"
    assert "超出模型上下文" in err_msg["parts"][0]["content"]


def test_memory_revocation_thread_invalidation_and_zero_leakage(client):
    bot = client.post("/api/bots", json={
        "name": "review",
        "purpose": "代码审查",
        "agentId": "ag_frontend",
    }).json()
    secret_fact = "UNIQUE-MEMORY-FACT-XYZ-98765"
    put = client.put(f"/api/bots/{bot['botId']}/memory", json={
        "expectedRevision": bot["bot"]["revision"],
        "content": f"- {secret_fact}\n",
    }).json()

    # Check credential rejection (422)
    bad = client.put(f"/api/bots/{bot['botId']}/memory", json={
        "expectedRevision": put["revision"],
        "content": "- token ghp_1234567890abcdefghij123456\n",
    })
    assert bad.status_code == 422

    # Send a turn so audit row & events exist
    r1 = client.post(f"/api/conversations/{bot['primaryConversationId']}/messages", json={"content": "hello"})
    assert r1.status_code == 202
    _wait_complete_messages(client, bot["primaryConversationId"], 2)

    # Check audit table and recent events do NOT leak memory body text
    with db_read() as db:
        audits = [dict(r) for r in db.execute("SELECT * FROM bot_run_contexts").fetchall()]
        run_row = db.execute("SELECT * FROM agent_runs WHERE conversation_id=? ORDER BY started_at DESC LIMIT 1", (bot["primaryConversationId"],)).fetchone()
    assert audits and secret_fact not in json.dumps(audits, ensure_ascii=False)
    for ev in list(event_bus._buffer):
        assert secret_fact not in json.dumps(ev.event, ensure_ascii=False)

    # Simulate paused run with granted memory -> clear memory -> resume MUST fail with 409
    with db_tx() as db:
        db.execute("UPDATE agent_runs SET state='paused', status='aborted', paused_at=? WHERE id=?", (int(time.time() * 1000), run_row["id"]))
    cleared = client.put(f"/api/bots/{bot['botId']}/memory", json={"expectedRevision": put["revision"], "content": ""})
    assert cleared.status_code == 200 and cleared.json()["entries"] == []
    resume_res = client.post(f"/api/conversations/{bot['primaryConversationId']}/runs/{run_row['id']}/resume")
    assert resume_res.status_code == 409
    assert "长期记忆" in resume_res.json()["detail"]

    # Delivery fingerprint changes when memory is cleared (preventing native thread reuse!)
    with db_read() as db:
        ctx_before = bot_identity.ResolvedBotContext.from_snapshot_dict(json.loads(run_row["bot_member_json"]))
        ctx_after = bot_identity.resolve_bot_identity(db, bot_id=bot["botId"], entry_kind="direct_chat", conversation_id=bot["primaryConversationId"], persist_audit=False)
    assert ctx_before.delivery_fingerprint() != ctx_after.delivery_fingerprint()
    # Ordinary chat history in primary chat was NOT deleted when memory was cleared
    assert len(client.get(f"/api/conversations/{bot['primaryConversationId']}/messages").json()["messages"]) >= 2


def test_p1_1_workflow_snapshot_and_db_never_leak_memory_body(client, monkeypatch):
    bot = client.post("/api/bots", json={"name": "review", "purpose": "严格代码审查", "agentId": "ag_frontend"}).json()
    secret_memory = "SECRET-MEMORY-BODY-NEVER-LEAK-42"
    put = client.put(f"/api/bots/{bot['botId']}/memory", json={
        "expectedRevision": bot["bot"]["revision"],
        "content": f"- {secret_memory}\n",
    })
    assert put.status_code == 200

    save(client, "wf_snap_leak", [node("rev", "bot", botId=bot["botId"], targetKind="bot"), node("out", "output")], [edge("rev", "out")])
    assert client.put(f"/api/bots/{bot['botId']}/memory-grants", json={
        "scopeKind": "workflow_node", "scopeId": "wf_snap_leak", "nodeId": "rev", "allowed": True,
    }).status_code == 200

    seen = []
    original = MockAdapter.stream

    async def capture(self, inp, abort_event):
        seen.append(inp.system_prompt)
        async for ev in original(self, inp, abort_event):
            yield ev

    monkeypatch.setattr(MockAdapter, "stream", capture)
    run_res = client.post("/api/workflows/wf_snap_leak/runs", json={"idempotencyKey": "leak-1", "input": {"text": "check"}})
    assert run_res.status_code == 201
    wait_for_run(client, "wf_snap_leak", run_res.json()["runId"], "completed", timeout=20)
    assert seen and secret_memory in seen[0]

    # Clear memory
    assert client.put(f"/api/bots/{bot['botId']}/memory", json={
        "expectedRevision": put.json()["revision"],
        "content": "",
    }).status_code == 200

    # Verify HTTP snapshot, WS snapshot, and persisted DB tables contain ZERO memory body text
    http_snap = client.get("/api/workflows/wf_snap_leak/snapshot").json()
    assert secret_memory not in json.dumps(http_snap, ensure_ascii=False)
    assert "memoryEntries" not in json.dumps(http_snap["nodeRuns"], ensure_ascii=False)

    from app.workflow import ws_hub
    ws_snap = ws_hub.snapshot("wf_snap_leak")
    assert secret_memory not in json.dumps(ws_snap, ensure_ascii=False)
    assert "botMember" not in json.dumps(ws_snap["nodeRuns"], ensure_ascii=False)

    with db_read() as db:
        wf_runs = [dict(r) for r in db.execute("SELECT bot_member_json, bot_snapshots_json FROM workflow_runs WHERE workflow_id='wf_snap_leak'")]
        node_runs = [dict(r) for r in db.execute("SELECT input_snapshot_json FROM workflow_node_runs")]
        agent_runs = [dict(r) for r in db.execute("SELECT bot_member_json FROM agent_runs")]
    for dump in (wf_runs, node_runs, agent_runs):
        text = json.dumps(dump, ensure_ascii=False)
        assert secret_memory not in text
        assert "memoryEntries" not in text


def test_p1_2_edit_resend_failure_preserves_original_chat_history(client, monkeypatch):
    bot = client.post("/api/bots", json={"name": "review", "purpose": "检查逻辑", "agentId": "ag_frontend"}).json()
    cid = bot["primaryConversationId"]
    r1 = client.post(f"/api/conversations/{cid}/messages", json={"content": "原始提问"})
    assert r1.status_code == 202
    msgs = _wait_complete_messages(client, cid, 2)
    assert len(msgs) == 2
    user_msg_id = next(m["id"] for m in msgs if m["role"] == "user")

    # Case A: SOUL.md missing -> pre-check rejects with 400 and leaves both original messages intact
    soul_path = get_bots_root() / bot["botId"] / "SOUL.md"
    saved_soul = soul_path.read_text(encoding="utf-8")
    soul_path.unlink()
    edit_res = client.post(f"/api/messages/{user_msg_id}/edit", json={"conversationId": cid, "content": "修改后的提问"})
    assert edit_res.status_code == 400
    after_msgs = client.get(f"/api/conversations/{cid}/messages").json()["messages"]
    assert len(after_msgs) == 2
    assert after_msgs[0]["id"] == user_msg_id

    # Case B: send_message fails AFTER withdraw -> rollback restores original 2 messages
    soul_path.write_text(saved_soul, encoding="utf-8")
    from app.services import conversation_service

    async def boom(**kwargs):
        raise RuntimeError("simulated send failure after withdraw")

    monkeypatch.setattr(conversation_service, "send_message", boom)
    edit_res2 = client.post(f"/api/messages/{user_msg_id}/edit", json={"conversationId": cid, "content": "再次修改"})
    assert edit_res2.status_code == 400
    restored_msgs = client.get(f"/api/conversations/{cid}/messages").json()["messages"]
    assert len(restored_msgs) == 2
    assert restored_msgs[0]["id"] == user_msg_id
    assert restored_msgs[0]["parts"][0]["content"] == "原始提问"


def test_p1_3_delete_workflow_and_group_cleans_memory_grants(client, monkeypatch):
    b1 = client.post("/api/bots", json={"name": "review", "purpose": "审查", "agentId": "ag_frontend"}).json()
    b2 = client.post("/api/bots", json={"name": "writer", "purpose": "写作", "agentId": "ag_frontend"}).json()
    secret = "RECREATED-WF-MUST-NOT-INHERIT-GRANT"
    assert client.put(f"/api/bots/{b1['botId']}/memory", json={
        "expectedRevision": b1["bot"]["revision"],
        "content": f"- {secret}\n",
    }).status_code == 200

    # 1. Workflow grant cleanup
    save(client, "wf_reuse_id", [node("review", "bot", botId=b1["botId"], targetKind="bot"), node("out", "output")], [edge("review", "out")])
    assert client.put(f"/api/bots/{b1['botId']}/memory-grants", json={
        "scopeKind": "workflow_node", "scopeId": "wf_reuse_id", "nodeId": "review", "allowed": True,
    }).status_code == 200
    assert client.delete("/api/workflows/wf_reuse_id").status_code == 204

    # Recreate with exact same workflow ID, node ID, and Bot ID
    save(client, "wf_reuse_id", [node("review", "bot", botId=b1["botId"], targetKind="bot"), node("out", "output")], [edge("review", "out")])
    grants = client.get("/api/bots/memory-grants?scopeKind=workflow_node&scopeId=wf_reuse_id&nodeId=review").json()["grants"]
    assert grants == []

    seen = []
    original = MockAdapter.stream

    async def capture(self, inp, abort_event):
        seen.append(inp.system_prompt)
        async for ev in original(self, inp, abort_event):
            yield ev

    monkeypatch.setattr(MockAdapter, "stream", capture)
    run_res = client.post("/api/workflows/wf_reuse_id/runs", json={"idempotencyKey": "reuse-1", "input": {"text": "go"}})
    assert run_res.status_code == 201
    wait_for_run(client, "wf_reuse_id", run_res.json()["runId"], "completed", timeout=20)
    assert seen and secret not in seen[0]

    # 2. Bot group deletion cleans group_chat memory grants
    grp = client.post("/api/conversations/bot-groups", json={
        "title": "临时群", "botIds": [b1["botId"], b2["botId"]],
    }).json()["conversation"]
    assert client.put(f"/api/bots/{b1['botId']}/memory-grants", json={
        "scopeKind": "group_chat", "scopeId": grp["id"], "nodeId": "", "allowed": True,
    }).status_code == 200
    assert client.delete(f"/api/conversations/{grp['id']}").status_code == 200
    with db_read() as db:
        leftover = db.execute("SELECT COUNT(*) FROM bot_memory_grants WHERE scope_id = ?", (grp["id"],)).fetchone()[0]
    assert leftover == 0


def test_p1_4_mid_run_memory_revocation_blocks_second_model_call(client, monkeypatch):
    from app.runner.model_loop import run_model_loop
    from app.tools.registry import tool_registry
    from app.tools.types import ToolResult

    bot = client.post("/api/bots", json={"name": "review", "purpose": "代码审查", "agentId": "ag_frontend"}).json()
    secret = "MID-RUN-REVOKED-SECRET-777"
    put = client.put(f"/api/bots/{bot['botId']}/memory", json={
        "expectedRevision": bot["bot"]["revision"],
        "content": f"- {secret}\n",
    })
    assert put.status_code == 200

    calls = []
    orig_execute = tool_registry.execute

    async def fake_execute(name, args, ctx):
        # Clear Bot memory while the tool runs between model turn 1 and turn 2
        with db_tx() as db:
            bot_files.commit_managed_file(db, bot["botId"], "memory", "", put.json()["revision"])
        return ToolResult(True, value={"ok": True})

    async def fake_stream(self, inp, abort_event):
        async def generate(messages, can_use_tools, turn_result):
            calls.append({"turn": len(calls) + 1, "hasSecret": secret in inp.system_prompt})
            if len(calls) == 1:
                turn_result.calls = [{"name": "list_files", "args": {}}]
                yield "text", "先查看目录"
            else:
                turn_result.text = "不应该进入第二轮"
                yield "text", "不应该进入第二轮"

        async for ev in run_model_loop(inp, abort_event, inp.model_id or "mock", inp.prompt, ["list_files"], generate):
            yield ev

    monkeypatch.setattr(MockAdapter, "stream", fake_stream)
    monkeypatch.setattr(tool_registry, "execute", fake_execute)

    res = client.post(f"/api/conversations/{bot['primaryConversationId']}/messages", json={"content": "检查项目"})
    assert res.status_code == 202
    run_id = res.json()["runIds"][0]

    # Wait until run reaches paused state
    deadline = time.monotonic() + 10.0
    row = None
    while time.monotonic() < deadline:
        with db_read() as db:
            row = db.execute("SELECT state, error FROM agent_runs WHERE id=?", (run_id,)).fetchone()
        if row and row["state"] in ("paused", "complete", "failed", "aborted"):
            break
        time.sleep(0.05)

    assert len(calls) == 1
    assert calls[0]["hasSecret"] is True
    assert row is not None and row["state"] == "paused"
    assert row["error"] and "长期记忆" in row["error"]
    monkeypatch.setattr(tool_registry, "execute", orig_execute)


def test_p2_5_bot_default_model_change_applies_to_primary_chat(client, monkeypatch):
    seen_models: list[str | None] = []
    original = MockAdapter.stream

    async def capture(self, inp, abort_event):
        seen_models.append(inp.model_id)
        async for ev in original(self, inp, abort_event):
            yield ev

    monkeypatch.setattr(MockAdapter, "stream", capture)
    bot = client.post("/api/bots", json={
        "name": "review",
        "purpose": "审查",
        "agentId": "ag_frontend",
        "modelId": "model-a",
        "reasoningEffort": "medium",
    }).json()
    cid = bot["primaryConversationId"]
    # Primary chat must NOT lock modelId in runtimeOverrides at creation time
    assert (bot["conversation"].get("runtimeOverrides") or {}).get("agents") is None

    # Update Bot default model to model-b
    upd = client.patch(f"/api/bots/{bot['botId']}", json={
        "expectedRevision": bot["bot"]["revision"],
        "modelId": "model-b",
    })
    assert upd.status_code == 200

    # Primary chat picks up model-b automatically
    assert client.post(f"/api/conversations/{cid}/messages", json={"content": "first"}).status_code == 202
    _wait_complete_messages(client, cid, 2)
    assert seen_models[-1] == "model-b"

    # Explicit per-chat override still takes precedence over Bot default
    ov = client.patch(f"/api/conversations/{cid}", json={
        "runtimeOverrides": {"agents": {"ag_frontend": {"modelId": "model-c"}}},
    })
    assert ov.status_code == 200
    assert client.post(f"/api/conversations/{cid}/messages", json={"content": "second"}).status_code == 202
    _wait_complete_messages(client, cid, 4)
    assert seen_models[-1] == "model-c"


def test_bot_agent_switch_scopes_and_execution(client, monkeypatch):
    seen = []
    original = MockAdapter.stream

    async def capture(self, inp, abort_event):
        seen.append(inp)
        async for ev in original(self, inp, abort_event):
            yield ev

    monkeypatch.setattr(MockAdapter, "stream", capture)
    with db_tx() as db:
        db.execute("UPDATE agents SET adapter_name='mock' WHERE id='ag_reviewer'")
    created = client.post("/api/bots", json={
        "name": "review", "agentId": "ag_frontend", "modelId": "original-model",
        "purpose": "Keep this review identity", "reasoningEffort": "high",
    }).json()
    bid, cid = created["botId"], created["primaryConversationId"]
    bot_url = f"/api/bots/{bid}"
    chat_url = f"/api/conversations/{cid}"
    memory = client.put(bot_url + "/memory", json={
        "expectedRevision": created["bot"]["revision"], "content": "- Prefer short reviews.\n",
    })
    assert memory.status_code == 200
    rev = memory.json()["revision"]
    assert client.patch(bot_url, json={"expectedRevision": rev, "agentId": "missing"}).status_code == 400
    result = client.patch(bot_url, json={"expectedRevision": rev, "agentId": "ag_reviewer"})
    assert result.status_code == 200, result.text
    updated = result.json()["bot"]
    assert updated["agentId"] == "ag_reviewer"
    assert updated["modelId"] is None and updated["reasoningEffort"] is None
    assert client.patch(bot_url, json={"expectedRevision": rev, "agentId": "ag_pm"}).status_code == 409
    other = client.post(bot_url + "/chats", json={}).json()["conversation"]
    assert other["agentIds"] == ["ag_reviewer"]
    assert client.post(chat_url + "/messages", json={"content": "before"}).status_code == 202
    _wait_complete_messages(client, cid, 2)
    assert seen[-1].agent_id == "ag_frontend" and seen[-1].model_id == "original-model"
    assert client.patch(chat_url + "/bot-agent", json={"agentId": "missing"}).status_code == 400
    switched = client.patch(chat_url + "/bot-agent", json={"agentId": "ag_reviewer"})
    assert switched.status_code == 200, switched.text
    assert switched.json()["conversation"]["agentIds"] == ["ag_reviewer"]
    assert client.post(chat_url + "/messages", json={"content": "after"}).status_code == 202
    messages = _wait_complete_messages(client, cid, 4)
    assert len(messages) == 4 and "Keep this review identity" in seen[-1].system_prompt
    assert seen[-1].agent_id == "ag_reviewer" and seen[-1].model_id != "original-model"
    assert "Prefer short reviews." in seen[-1].system_prompt
    assert client.patch(chat_url + "/bot-agent", json={"agentId": "ag_frontend"}).status_code == 200
    assert client.get(bot_url).json()["bot"]["agentId"] == "ag_reviewer"
    chats = {c["id"]: c for c in client.get("/api/conversations").json()["conversations"]}
    assert chats[cid]["agentIds"] == ["ag_frontend"]
    assert chats[other["id"]]["agentIds"] == ["ag_reviewer"]
    with db_tx() as db:
        db.execute("UPDATE agent_runs SET state='paused', status='aborted' WHERE conversation_id=?", (cid,))
    assert client.patch(chat_url + "/bot-agent", json={"agentId": "ag_pm"}).status_code == 409
    ordinary = client.post("/api/conversations", json={"mode": "single", "agentIds": ["ag_frontend"]}).json()["conversation"]
    assert client.patch(f"/api/conversations/{ordinary['id']}/bot-agent", json={"agentId": "ag_pm"}).status_code == 400


def test_p2_6_missing_memory_file_degrades_gracefully_without_blocking_chat(client, monkeypatch):
    seen_prompts: list[str] = []
    original = MockAdapter.stream

    async def capture(self, inp, abort_event):
        seen_prompts.append(inp.system_prompt)
        async for ev in original(self, inp, abort_event):
            yield ev

    monkeypatch.setattr(MockAdapter, "stream", capture)
    bot = client.post("/api/bots", json={"name": "review", "purpose": "代码审查职责", "agentId": "ag_frontend"}).json()
    cid = bot["primaryConversationId"]

    # Delete MEMORY.md on disk
    mem_path = get_bots_root() / bot["botId"] / "MEMORY.md"
    mem_path.unlink()

    res = client.post(f"/api/conversations/{cid}/messages", json={"content": "帮我看看"})
    assert res.status_code == 202, res.text
    msgs = _wait_complete_messages(client, cid, 2)
    agent_msg = next(m for m in msgs if m["role"] == "agent")
    assert agent_msg["status"] == "complete"
    assert len(seen_prompts) == 1
    assert "代码审查职责" in seen_prompts[0]
    assert "<bot_memory>" not in seen_prompts[0]

    with db_read() as db:
        audit = db.execute(
            "SELECT memory_load_warning FROM bot_run_contexts WHERE bot_id=? ORDER BY created_at DESC LIMIT 1",
            (bot["botId"],),
        ).fetchone()
    assert audit is not None and audit["memory_load_warning"] == "本轮未加载记忆"

    # Saving new memory via API cleanly recreates the missing MEMORY.md
    recreate = client.put(f"/api/bots/{bot['botId']}/memory", json={
        "expectedRevision": bot["bot"]["revision"],
        "content": "- 恢复后的长期记忆。\n",
    })
    assert recreate.status_code == 200, recreate.text
    assert mem_path.is_file()


def test_p2_7_context_budget_zero_and_oversized_history_and_native_handoff(client):
    from app.adapters.external.history import handoff_budget
    from app.adapters.types import AdapterInput
    from app.services.conversation_context import build_history_for

    bot = client.post("/api/bots", json={"name": "review", "purpose": "审查", "agentId": "ag_frontend"}).json()
    cid = bot["primaryConversationId"]
    # Seed one long history message
    assert client.post(f"/api/conversations/{cid}/messages", json={"content": "A" * 600}).status_code == 202
    _wait_complete_messages(client, cid, 2)

    # 1. Zero remaining history budget -> returns [] (must NOT force 1 message)
    assert build_history_for(conversation_id=cid, current_agent_id="ag_frontend", max_tokens=0) == []
    # 2. Single oversized history message exceeding max_tokens -> returns []
    assert build_history_for(conversation_id=cid, current_agent_id="ag_frontend", max_tokens=5) == []

    # 3. Native provider handoff_budget deducts Bot identity + memory system_prompt cost
    big_sys = "<bot_identity>" + ("职责" * 5000) + "</bot_identity>"
    base_inp = AdapterInput(
        agent_id="ag_frontend",
        conversation_id=cid,
        run_id="run_test",
        prompt="hi",
        workspace_path=".",
        system_prompt=big_sys,
        api_key=None,
        api_base_url=None,
        model_id="mock",
        tool_names=[],
        bot_context=None,
    )
    bot_inp = AdapterInput(
        agent_id="ag_frontend",
        conversation_id=cid,
        run_id="run_test",
        prompt="hi",
        workspace_path=".",
        system_prompt=big_sys,
        api_key=None,
        api_base_url=None,
        model_id="mock",
        tool_names=[],
        bot_context={"botId": bot["botId"]},
    )
    state = {"window": 48000}
    b_plain = handoff_budget(base_inp, state, resumed=False)
    b_bot = handoff_budget(bot_inp, state, resumed=False)
    assert b_bot < b_plain
    # When system_prompt consumes entire remaining window, handoff budget drops to 0
    assert handoff_budget(bot_inp, {"window": 20000}, resumed=False) == 0
    # Unified history_max_tokens clamp from assemble_bot_prompt_and_budget
    bot_inp.history_max_tokens = 0
    assert handoff_budget(bot_inp, {"window": 128000}, resumed=False) == 0
    # Chinese history estimation matches UTF-8 byte budget (30 CJK chars ~ 30 tokens -> dropped under max_tokens=20)
    from app.services.conversation_context import estimate_tokens
    assert estimate_tokens("中" * 30) >= 30


def test_r2_p1_1_acp_opencode_pi_block_revoked_memory_before_send(client, monkeypatch):
    from types import SimpleNamespace
    import pytest
    from app.adapters.external import acp_stream, opencode, pi
    from app.adapters.types import AdapterInput
    from app.runner.model_loop import BotAccessRevokedError

    bot = client.post("/api/bots", json={"name": "review", "purpose": "审查", "agentId": "ag_frontend"}).json()
    put = client.put(f"/api/bots/{bot['botId']}/memory", json={
        "expectedRevision": bot["bot"]["revision"],
        "content": "- SECRET-EXTERNAL-MEMORY-123\n",
    }).json()

    with db_read() as db:
        ctx = bot_identity.resolve_bot_identity(
            db, bot_id=bot["botId"], entry_kind="direct_chat",
            conversation_id=bot["primaryConversationId"], persist_audit=False,
        )

    def clear_memory():
        with db_tx() as db:
            bot_files.commit_managed_file(db, bot["botId"], "memory", "", put["revision"])

    def verify():
        with db_read() as db:
            return bot_identity.verify_live_memory_access(db, ctx)

    def make_inp(session):
        return AdapterInput(
            agent_id="ag_frontend",
            conversation_id=bot["primaryConversationId"],
            run_id="run_ext",
            prompt="hello",
            workspace_path=".",
            system_prompt="<bot_memory>SECRET-EXTERNAL-MEMORY-123</bot_memory>",
            api_key=None,
            api_base_url=None,
            model_id="mock",
            tool_names=[],
            external_session=session,
            mcp_server=SimpleNamespace(token="tok"),
            mcp_url="http://127.0.0.1:1/mcp",
            provider_events=asyncio.Queue(),
            bot_context=ctx.delivery_fingerprint(),
            verify_bot_access=verify,
        )

    # 1. ACP: memory cleared during runtime.open -> runtime.prompt must NEVER be called
    acp_prompt_calls = []

    class FakeAcpRuntime:
        can_steer = False

        def __init__(self, *args, **kwargs):
            pass

        def mcp(self, url, token):
            return []

        async def open(self, native_thread, mcp_cfg):
            clear_memory()
            return "thr_acp", False, {}

        async def configure(self, state, opts, model_id):
            return None

        async def prompt(self, blocks):
            acp_prompt_calls.append(blocks)
            return {}

    monkeypatch.setattr(acp_stream, "AcpSessionRuntime", FakeAcpRuntime)
    acp_session = SimpleNamespace(
        client=SimpleNamespace(notifications=asyncio.Queue(), drain_notifications=lambda: []),
        instance=SimpleNamespace(driverKind="claude-acp"),
        instance_id="inst_acp",
        native_thread=None,
        history_state={},
    )

    async def run_acp():
        async for _ in acp_stream.stream_acp(make_inp(acp_session), asyncio.Event(), lambda k, **f: {"type": k, **f}):
            pass

    with pytest.raises(BotAccessRevokedError):
        asyncio.run(run_acp())
    assert acp_prompt_calls == []

    # Re-populate memory for OpenCode test
    put2 = client.put(f"/api/bots/{bot['botId']}/memory", json={
        "expectedRevision": put["revision"] + 1,
        "content": "- SECRET-EXTERNAL-MEMORY-456\n",
    }).json()
    with db_read() as db:
        ctx = bot_identity.resolve_bot_identity(
            db, bot_id=bot["botId"], entry_kind="direct_chat",
            conversation_id=bot["primaryConversationId"], persist_audit=False,
        )
    rev_holder = {"rev": put2["revision"]}

    def clear_memory_2():
        with db_tx() as db:
            bot_files.commit_managed_file(db, bot["botId"], "memory", "", rev_holder["rev"])
        rev_holder["rev"] += 1

    # 2. OpenCode: memory cleared during create_session -> prompt_async must NEVER be called
    oc_prompt_calls = []

    class FakeOpenCodeClient:
        async def register_mcp(self, *args, **kwargs):
            return None

        async def create_session(self, cwd):
            clear_memory_2()
            return "thr_oc"

        async def events(self, cwd, on_connected=None):
            if on_connected:
                on_connected()
            await asyncio.sleep(5)
            yield {}

        async def prompt_async(self, *args, **kwargs):
            oc_prompt_calls.append((args, kwargs))

    oc_session = SimpleNamespace(
        client=FakeOpenCodeClient(),
        instance=SimpleNamespace(driverKind="opencode"),
        instance_id="inst_oc",
        native_thread=None,
        history_state={},
    )

    async def run_oc():
        async for _ in opencode.stream_opencode(make_inp(oc_session), asyncio.Event(), lambda k, **f: {"type": k, **f}):
            pass

    with pytest.raises(BotAccessRevokedError):
        asyncio.run(run_oc())
    assert oc_prompt_calls == []

    # 3. Pi: memory cleared during get_state -> command("prompt") must NEVER be called
    put3 = client.put(f"/api/bots/{bot['botId']}/memory", json={
        "expectedRevision": rev_holder["rev"],
        "content": "- SECRET-EXTERNAL-MEMORY-789\n",
    }).json()
    rev_holder["rev"] = put3["revision"]
    with db_read() as db:
        ctx = bot_identity.resolve_bot_identity(
            db, bot_id=bot["botId"], entry_kind="direct_chat",
            conversation_id=bot["primaryConversationId"], persist_audit=False,
        )
    pi_prompt_calls = []

    class FakePiClient:
        def __init__(self):
            self.notifications = asyncio.Queue()

        async def command(self, cmd, params=None, timeout=30.0):
            if cmd == "get_state":
                clear_memory_2()
                return {"sessionId": "thr_pi"}
            if cmd == "prompt":
                pi_prompt_calls.append(params)
            return {}

    pi_session = SimpleNamespace(
        client=FakePiClient(),
        instance=SimpleNamespace(driverKind="pi"),
        instance_id="inst_pi",
        native_thread=None,
        history_state={},
    )

    async def run_pi():
        async for _ in pi.stream_pi(make_inp(pi_session), asyncio.Event(), lambda k, **f: {"type": k, **f}):
            pass

    with pytest.raises(BotAccessRevokedError):
        asyncio.run(run_pi())
    assert pi_prompt_calls == []


def test_r2_p1_2_edit_rollback_preserves_prior_run_steps(client, monkeypatch):
    bot = client.post("/api/bots", json={"name": "review", "purpose": "检查逻辑", "agentId": "ag_frontend"}).json()
    cid = bot["primaryConversationId"]

    # Turn 1
    assert client.post(f"/api/conversations/{cid}/messages", json={"content": "第一轮提问"}).status_code == 202
    msgs1 = _wait_complete_messages(client, cid, 2)
    run1_id = next(m["runId"] for m in msgs1 if m["role"] == "agent")
    with db_tx() as db:
        db.execute(
            "INSERT INTO run_steps(run_id, step_id, kind, status, replay_policy, tool_call_id, result_json) VALUES(?, 'tool:0:0', 'tool_exec', 'complete', 'replay', 'tc1', '{\"ok\":true}')",
            (run1_id,),
        )

    # Turn 2
    assert client.post(f"/api/conversations/{cid}/messages", json={"content": "第二轮提问"}).status_code == 202
    msgs2 = _wait_complete_messages(client, cid, 4)
    assert len(msgs2) == 4
    turn2_user_id = [m["id"] for m in msgs2 if m["role"] == "user"][-1]
    run2_id = [m["runId"] for m in msgs2 if m["role"] == "agent"][-1]
    with db_tx() as db:
        db.execute(
            "INSERT INTO run_steps(run_id, step_id, kind, status, replay_policy, tool_call_id, result_json) VALUES(?, 'tool:0:0', 'tool_exec', 'complete', 'replay', 'tc2', '{\"ok\":true}')",
            (run2_id,),
        )

    # Simulate send_message failing AFTER withdraw on Turn 2 edit
    from app.services import conversation_service

    async def boom(**kwargs):
        raise RuntimeError("boom after withdraw")

    monkeypatch.setattr(conversation_service, "send_message", boom)
    res = client.post(f"/api/messages/{turn2_user_id}/edit", json={"conversationId": cid, "content": "修改第二轮"})
    assert res.status_code == 400

    # All 4 messages AND run_steps for BOTH Turn 1 and Turn 2 MUST survive rollback!
    after_msgs = client.get(f"/api/conversations/{cid}/messages").json()["messages"]
    assert len(after_msgs) == 4
    with db_read() as db:
        r1_steps = db.execute("SELECT COUNT(*) FROM run_steps WHERE run_id=?", (run1_id,)).fetchone()[0]
        r2_steps = db.execute("SELECT COUNT(*) FROM run_steps WHERE run_id=?", (run2_id,)).fetchone()[0]
    assert r1_steps == 1
    assert r2_steps == 1


def test_r2_p2_2_native_history_prompt_omits_history_when_budget_is_zero_or_tiny():
    from types import SimpleNamespace
    from app.adapters.external.history import history_prompt
    from app.adapters.types import AdapterInput

    history = [
        {"role": "user", "content": "历史问题 " + ("内容" * 80), "messageId": "m1"},
        {"role": "assistant", "content": "历史回复 " + ("分析" * 80), "messageId": "m2"},
    ]

    for budget_tokens in (0, 100):
        saved = []
        session = SimpleNamespace(history_state={}, save_history=lambda st: saved.append(dict(st)))
        inp = AdapterInput(
            agent_id="ag_frontend",
            conversation_id="conv_1",
            run_id="run_1",
            prompt="当前任务",
            workspace_path=".",
            system_prompt="<bot_identity>审查员</bot_identity>",
            api_key=None,
            api_base_url=None,
            model_id="mock",
            tool_names=[],
            history=history,
            external_session=session,
            session_scope_key="bot:bot_1",
            bot_context={"botId": "bot_1"},
            history_max_tokens=budget_tokens,
        )
        out = asyncio.run(history_prompt(inp, False))
        assert "当前任务" in out
        assert "omitted" in out.lower()
        assert "历史回复" not in out
        assert saved and saved[-1]["status"] == "omitted"
        assert saved[-1]["omitted"] == ["m1", "m2"]

    # Sufficient budget (1000 tokens) includes history normally
    saved_ok = []
    session_ok = SimpleNamespace(history_state={}, save_history=lambda st: saved_ok.append(dict(st)))
    inp_ok = AdapterInput(
        agent_id="ag_frontend",
        conversation_id="conv_1",
        run_id="run_1",
        prompt="当前任务",
        workspace_path=".",
        system_prompt="<bot_identity>审查员</bot_identity>",
        api_key=None,
        api_base_url=None,
        model_id="mock",
        tool_names=[],
        history=history,
        external_session=session_ok,
        session_scope_key="bot:bot_1",
        bot_context={"botId": "bot_1"},
        history_max_tokens=1000,
    )
    out_ok = asyncio.run(history_prompt(inp_ok, False))
    assert "历史回复" in out_ok and "当前任务" in out_ok


def test_r2_p2_3_revoke_and_regrant_invalidates_old_run_and_rotates_fingerprint(client):
    b1 = client.post("/api/bots", json={"name": "review", "purpose": "审查", "agentId": "ag_frontend"}).json()
    b2 = client.post("/api/bots", json={"name": "writer", "purpose": "写作", "agentId": "ag_frontend"}).json()
    assert client.put(f"/api/bots/{b1['botId']}/memory", json={
        "expectedRevision": b1["bot"]["revision"],
        "content": "- 必须核对权限。\n",
    }).status_code == 200
    grp = client.post("/api/conversations/bot-groups", json={
        "title": "安全评审群", "botIds": [b1["botId"], b2["botId"]],
    }).json()["conversation"]

    # 1. First grant -> send turn -> pause run
    g1 = client.put(f"/api/bots/{b1['botId']}/memory-grants", json={
        "scopeKind": "group_chat", "scopeId": grp["id"], "nodeId": "", "allowed": True,
    })
    assert g1.status_code == 200
    r1 = client.post(f"/api/conversations/{grp['id']}/messages", json={"content": "@review 检查一次"})
    assert r1.status_code == 202
    _wait_complete_messages(client, grp["id"], 2)
    with db_read() as db:
        run_row = db.execute("SELECT * FROM agent_runs WHERE conversation_id=? ORDER BY started_at DESC LIMIT 1", (grp["id"],)).fetchone()
    ctx1 = bot_identity.ResolvedBotContext.from_snapshot_dict(json.loads(run_row["bot_member_json"]))
    assert ctx1.memory_granted and ctx1.memory_grant_id

    with db_tx() as db:
        db.execute("UPDATE agent_runs SET state='paused', status='aborted', paused_at=? WHERE id=?", (int(time.time() * 1000), run_row["id"]))

    # 2. Revoke grant -> old run cannot resume
    assert client.put(f"/api/bots/{b1['botId']}/memory-grants", json={
        "scopeKind": "group_chat", "scopeId": grp["id"], "nodeId": "", "allowed": False,
    }).status_code == 200
    assert client.post(f"/api/conversations/{grp['id']}/runs/{run_row['id']}/resume").status_code == 409

    # 3. Re-grant -> old run STILL cannot resume AND new run gets a new grantId & fingerprint!
    g2 = client.put(f"/api/bots/{b1['botId']}/memory-grants", json={
        "scopeKind": "group_chat", "scopeId": grp["id"], "nodeId": "", "allowed": True,
    })
    assert g2.status_code == 200
    resume_after_regrant = client.post(f"/api/conversations/{grp['id']}/runs/{run_row['id']}/resume")
    assert resume_after_regrant.status_code == 409
    assert "重新签发" in resume_after_regrant.json()["detail"]

    with db_read() as db:
        ctx2 = bot_identity.resolve_bot_identity(
            db, bot_id=b1["botId"], entry_kind="group_chat", conversation_id=grp["id"], persist_audit=False,
        )
    assert ctx2.memory_granted and ctx2.memory_grant_id != ctx1.memory_grant_id
    assert ctx2.delivery_fingerprint() != ctx1.delivery_fingerprint()

    # 4. Legacy snapshot missing memoryGrantId MUST also be rejected on resume (cannot bypass grant version check)
    legacy_member = json.loads(run_row["bot_member_json"])
    legacy_member.pop("memoryGrantId", None)
    with db_tx() as db:
        db.execute("UPDATE agent_runs SET bot_member_json=? WHERE id=?", (json.dumps(legacy_member, ensure_ascii=False), run_row["id"]))
    legacy_resume = client.post(f"/api/conversations/{grp['id']}/runs/{run_row['id']}/resume")
    assert legacy_resume.status_code == 409
    assert "授权" in legacy_resume.json()["detail"]


def test_r3_p1_codex_never_sends_memory_in_thread_start_or_resume_when_revoked():
    from types import SimpleNamespace
    import pytest
    from app.adapters.external.adapter import ExternalProviderAdapter
    from app.adapters.external.rpc import RpcError
    from app.adapters.types import AdapterInput
    from app.runner.model_loop import BotAccessRevokedError

    # Case A: revoked before stream starts -> thread/start NEVER receives baseInstructions
    calls_a = []

    class FakeCodexClientA:
        def __init__(self):
            self.notifications = asyncio.Queue()

        async def call(self, method, params=None, timeout=30.0):
            calls_a.append((method, params))
            return {"thread": {"id": "thr_1"}, "turn": {"id": "turn_1"}}

    session_a = SimpleNamespace(
        client=FakeCodexClientA(),
        instance=SimpleNamespace(
            driverKind="codex", apiKey=None, env={},
            config=SimpleNamespace(apiBaseUrl=None, acpAgentId=None, launchArgs=[], binaryPath=None),
        ),
        instance_id="inst_codex",
        native_thread=None,
        history_state={},
    )
    inp_a = AdapterInput(
        agent_id="ag_frontend",
        conversation_id="conv_1",
        run_id="run_1",
        prompt="hello",
        workspace_path=".",
        system_prompt="<bot_memory>SECRET-CODEX-MEMORY</bot_memory>",
        api_key=None,
        api_base_url=None,
        model_id="o3",
        tool_names=[],
        external_session=session_a,
        mcp_server=SimpleNamespace(token="tok"),
        mcp_url="http://127.0.0.1:1/mcp",
        provider_events=asyncio.Queue(),
        bot_context={"botId": "bot_1"},
        verify_bot_access=lambda: (False, "记忆已撤销"),
    )

    async def run_a():
        async for _ in ExternalProviderAdapter().stream(inp_a, asyncio.Event()):
            pass

    with pytest.raises(BotAccessRevokedError):
        asyncio.run(run_a())
    assert calls_a == []

    # Case B: allowed at thread/resume, fails with RpcError and revoked before fallback thread/start
    calls_b = []
    state = {"allowed": True}

    class FakeCodexClientB:
        def __init__(self):
            self.notifications = asyncio.Queue()

        async def call(self, method, params=None, timeout=30.0):
            calls_b.append((method, params))
            if method == "thread/resume":
                state["allowed"] = False
                raise RpcError("thread expired")
            return {"thread": {"id": "thr_new"}, "turn": {"id": "turn_new"}}

    session_b = SimpleNamespace(
        client=FakeCodexClientB(),
        instance=SimpleNamespace(
            driverKind="codex", apiKey=None, env={},
            config=SimpleNamespace(apiBaseUrl=None, acpAgentId=None, launchArgs=[], binaryPath=None),
        ),
        instance_id="inst_codex",
        native_thread="thr_old",
        history_state={},
    )
    inp_b = AdapterInput(
        agent_id="ag_frontend",
        conversation_id="conv_1",
        run_id="run_2",
        prompt="hello",
        workspace_path=".",
        system_prompt="<bot_memory>SECRET-CODEX-MEMORY</bot_memory>",
        api_key=None,
        api_base_url=None,
        model_id="o3",
        tool_names=[],
        external_session=session_b,
        mcp_server=SimpleNamespace(token="tok"),
        mcp_url="http://127.0.0.1:1/mcp",
        provider_events=asyncio.Queue(),
        bot_context={"botId": "bot_1"},
        verify_bot_access=lambda: (state["allowed"], None if state["allowed"] else "记忆已撤销"),
    )

    async def run_b():
        async for _ in ExternalProviderAdapter().stream(inp_b, asyncio.Event()):
            pass

    with pytest.raises(BotAccessRevokedError):
        asyncio.run(run_b())
    assert [m for m, _ in calls_b] == ["thread/resume"]


def test_r3_p2_external_session_rebuild_succeeds_at_zero_history_budget(client, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.adapters.external.history import history_prompt
    from app.adapters.types import AdapterInput
    from app.services import external_sessions as ext_mod
    from app.services.provider_instances import NewInstance

    bot = client.post("/api/bots", json={"name": "review", "purpose": "审查", "agentId": "ag_frontend"}).json()
    cid = bot["primaryConversationId"]
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir(parents=True, exist_ok=True)
    now = int(time.time() * 1000)

    with db_tx() as db:
        db.execute(
            """INSERT INTO provider_instances(id, driver_kind, display_name, enabled, config_json, created_at, updated_at)
               VALUES('pi_rebuild', 'codex', 'Codex', 1, '{}', ?, ?)""",
            (now, now),
        )

    fake_instance = NewInstance(driverKind="codex", displayName="Codex", enabled=True)

    class FakeClient:
        def __init__(self):
            self.reader = SimpleNamespace(done=lambda: False)
            self.requests = set()
            self.handler = None
            self.runtime_secrets = ()

        async def close(self):
            return None

    fake_driver = SimpleNamespace(open=lambda *a, **kw: asyncio.sleep(0, result=FakeClient()))
    monkeypatch.setitem(ext_mod.DRIVERS, "codex", fake_driver)
    monkeypatch.setattr(ext_mod.external_sessions, "config", lambda _agent: ("pi_rebuild", fake_instance))

    agent = {"id": "ag_frontend", "adapterName": "external", "providerInstanceId": "pi_rebuild"}
    inp = AdapterInput(
        agent_id="ag_frontend",
        conversation_id=cid,
        run_id="run_rebuild_zero",
        prompt="当前任务",
        workspace_path=str(ws_dir),
        system_prompt="<bot_identity>审查员</bot_identity>",
        api_key=None,
        api_base_url=None,
        model_id="o3",
        tool_names=[],
        history=[{"role": "user", "content": "历史消息" * 50, "messageId": "m1"}],
        session_scope_key=f"bot:{bot['botId']}",
        bot_context={"botId": bot["botId"]},
        history_max_tokens=0,
    )

    async def exercise():
        # First lease: bind an active native thread and mark handoff status='pending' to force rebuild next turn
        async with ext_mod.external_sessions.lease(agent, inp, asyncio.Event()) as first_session:
            first_session.history_state = {"status": "pending", "used": 90000, "window": 100000}
            ext_mod.external_sessions.bind(inp, first_session, "thr_old")
            first_session.save_history({"status": "pending", "used": 90000, "window": 100000})

        # Second lease at zero history budget: rebuild path MUST NOT raise HandoffBudgetError
        async with ext_mod.external_sessions.lease(agent, inp, asyncio.Event()) as rebuilt:
            assert rebuilt.replaced_thread == "thr_old"
            assert rebuilt.native_thread is None
            inp.external_session = rebuilt
            out = await history_prompt(inp, False, codex=True)
            assert "当前任务" in out
            assert "omitted" in out.lower()

    asyncio.run(exercise())
