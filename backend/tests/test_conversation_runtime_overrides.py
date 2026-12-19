import asyncio
import json
import time

from fastapi.testclient import TestClient

from app.adapters.registry import adapter_registry
from app.db.client import close_db, db_read, init_db
from app.main import app


def test_patch_runtime_overrides_validates_and_isolates_conversations(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    close_db()
    init_db()
    try:
        with TestClient(app) as client:
            agent = client.post(
                "/api/agents",
                json={
                    "name": "Chat Worker",
                    "description": "Test",
                    "systemPrompt": "Hi",
                    "adapterName": "mock",
                    "modelProvider": "openai",
                    "modelId": "gpt-4o",
                },
            ).json()["agent"]

            c1 = client.post(
                "/api/conversations",
                json={"title": "Conv 1", "mode": "single", "agentIds": [agent["id"]]},
            ).json()["conversation"]
            c2 = client.post(
                "/api/conversations",
                json={"title": "Conv 2", "mode": "single", "agentIds": [agent["id"]]},
            ).json()["conversation"]

            # Reject unsupported keys
            bad = client.patch(
                f"/api/conversations/{c1['id']}",
                json={"runtimeOverrides": {"unknown": {}}},
            )
            assert bad.status_code == 400

            # Override only Conv 1
            patched = client.patch(
                f"/api/conversations/{c1['id']}",
                json={
                    "runtimeOverrides": {
                        "agents": {agent["id"]: {"modelId": "gpt-5.4", "reasoningEffort": "high"}},
                        "workflowNodes": {"wf_demo": {"n1": {"modelId": "claude-sonnet-4-6", "reasoningEffort": "max"}}},
                    }
                },
            )
            assert patched.status_code == 200
            assert patched.json()["conversation"]["runtimeOverrides"] == {
                "agents": {agent["id"]: {"modelId": "gpt-5.4", "reasoningEffort": "high"}},
                "workflowNodes": {"wf_demo": {"n1": {"modelId": "claude-sonnet-4-6", "reasoningEffort": "max"}}},
            }

            # Global agent and Conv 2 remain completely untouched
            all_agents = client.get("/api/agents").json()["agents"]
            saved_agent = next(a for a in all_agents if a["id"] == agent["id"])
            assert saved_agent["modelId"] == "gpt-4o"

            all_convs = client.get("/api/conversations").json()["conversations"]
            saved_c2 = next(c for c in all_convs if c["id"] == c2["id"])
            assert saved_c2["runtimeOverrides"] == {}

            # Clearing returns empty dict
            cleared = client.patch(
                f"/api/conversations/{c1['id']}",
                json={"runtimeOverrides": {}},
            )
            assert cleared.status_code == 200
            assert cleared.json()["conversation"]["runtimeOverrides"] == {}
    finally:
        close_db()


def test_agent_runner_applies_conversation_override_only_to_that_conversation(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    close_db()
    init_db()
    captured: list[tuple[str, str | None, dict]] = []

    class RecordingMockAdapter:
        name = "mock"

        async def stream(self, inp, abort_event):
            captured.append((inp.conversation_id, inp.model_id, dict(inp.provider_options)))
            now = int(time.time() * 1000)
            mid = f"msg_rec_{len(captured)}"
            yield {"type": "message.start", "conversationId": inp.conversation_id, "messageId": mid, "agentId": inp.agent_id, "runId": inp.run_id, "timestamp": now}
            yield {"type": "part.start", "conversationId": inp.conversation_id, "messageId": mid, "partIndex": 0, "part": {"type": "text", "content": ""}, "timestamp": now}
            yield {"type": "part.delta", "conversationId": inp.conversation_id, "messageId": mid, "partIndex": 0, "delta": {"type": "text.append", "text": "ok"}, "timestamp": now}
            yield {"type": "part.end", "conversationId": inp.conversation_id, "messageId": mid, "partIndex": 0, "timestamp": now}
            yield {"type": "message.end", "conversationId": inp.conversation_id, "messageId": mid, "timestamp": now}

    monkeypatch.setitem(adapter_registry._adapters, "mock", RecordingMockAdapter())
    try:
        with TestClient(app) as client:
            agent = client.post(
                "/api/agents",
                json={
                    "name": "Solo",
                    "description": "Test",
                    "systemPrompt": "Hi",
                    "adapterName": "mock",
                    "modelProvider": "openai",
                    "modelId": "gpt-4o",
                },
            ).json()["agent"]

            c1 = client.post("/api/conversations", json={"mode": "single", "agentIds": [agent["id"]]}).json()["conversation"]
            c2 = client.post("/api/conversations", json={"mode": "single", "agentIds": [agent["id"]]}).json()["conversation"]

            client.patch(
                f"/api/conversations/{c1['id']}",
                json={"runtimeOverrides": {"agents": {agent["id"]: {"modelId": "gpt-5.4", "reasoningEffort": "high"}}}},
            )

            for conv_id in (c1["id"], c2["id"]):
                sent = client.post(f"/api/conversations/{conv_id}/messages", json={"content": "hello"})
                assert sent.status_code == 202
                run_id = sent.json()["runIds"][0]
                for _ in range(100):
                    with db_read() as db:
                        state = db.execute("SELECT state FROM agent_runs WHERE id=?", (run_id,)).fetchone()[0]
                    if state != "running":
                        break
                    time.sleep(0.02)

            by_conv = {cid: (model, opts) for cid, model, opts in captured}
            assert by_conv[c1["id"]] == ("gpt-5.4", {"reasoningEffort": "high"})
            assert by_conv[c2["id"]] == ("gpt-4o", {})
    finally:
        close_db()


def test_workflow_node_override_does_not_mutate_workflow_or_other_conversations(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    close_db()
    init_db()
    captured: list[tuple[str, str | None, dict]] = []

    class RecordingMockAdapter:
        name = "mock"

        async def stream(self, inp, abort_event):
            captured.append((inp.conversation_id, inp.model_id, dict(inp.provider_options)))
            now = int(time.time() * 1000)
            mid = f"msg_wf_{len(captured)}"
            yield {"type": "message.start", "conversationId": inp.conversation_id, "messageId": mid, "agentId": inp.agent_id, "runId": inp.run_id, "timestamp": now}
            yield {"type": "part.start", "conversationId": inp.conversation_id, "messageId": mid, "partIndex": 0, "part": {"type": "text", "content": ""}, "timestamp": now}
            yield {"type": "part.delta", "conversationId": inp.conversation_id, "messageId": mid, "partIndex": 0, "delta": {"type": "text.append", "text": "done"}, "timestamp": now}
            yield {"type": "part.end", "conversationId": inp.conversation_id, "messageId": mid, "partIndex": 0, "timestamp": now}
            yield {"type": "message.end", "conversationId": inp.conversation_id, "messageId": mid, "timestamp": now}

    monkeypatch.setitem(adapter_registry._adapters, "mock", RecordingMockAdapter())
    try:
        with TestClient(app) as client:
            agent = client.post(
                "/api/agents",
                json={
                    "name": "WF Worker",
                    "description": "Test",
                    "systemPrompt": "Hi",
                    "adapterName": "mock",
                    "modelProvider": "openai",
                    "modelId": "gpt-4o",
                },
            ).json()["agent"]

            wf = client.post(
                "/api/workflows",
                json={
                    "id": "wf_override_test",
                    "name": "Override Test Flow",
                    "description": "",
                    "updatedAt": int(time.time() * 1000),
                    "nodes": [
                        {"id": "n_start", "type": "workflowNode", "position": {"x": 0, "y": 0}, "data": {"kind": "start", "title": "Start", "description": ""}},
                        {
                            "id": "n_agent",
                            "type": "workflowNode",
                            "position": {"x": 200, "y": 0},
                            "data": {
                                "kind": "agent",
                                "title": "Worker",
                                "description": "",
                                "agentId": agent["id"],
                                "modelId": "gpt-4o-mini",
                                "prompt": "{{input.text}}",
                                "allowTools": True,
                            },
                        },
                    ],
                    "edges": [{"id": "e1", "source": "n_start", "target": "n_agent"}],
                },
            ).json()["workflow"]

            c1 = client.post("/api/conversations", json={"workflowId": wf["id"]}).json()["conversation"]
            c2 = client.post("/api/conversations", json={"workflowId": wf["id"]}).json()["conversation"]

            # Override n_agent ONLY in c1
            client.patch(
                f"/api/conversations/{c1['id']}",
                json={
                    "runtimeOverrides": {
                        "workflowNodes": {
                            wf["id"]: {"n_agent": {"modelId": "gpt-5.4", "reasoningEffort": "xhigh"}}
                        }
                    }
                },
            )

            for conv_id in (c1["id"], c2["id"]):
                sent = client.post(f"/api/conversations/{conv_id}/messages", json={"content": "go"})
                assert sent.status_code == 202
                wf_run_id = sent.json()["workflow"]["runId"]
                for _ in range(120):
                    with db_read() as db:
                        status = db.execute("SELECT status FROM workflow_runs WHERE id=?", (wf_run_id,)).fetchone()[0]
                    if status in ("completed", "failed", "cancelled"):
                        break
                    time.sleep(0.03)
                assert status == "completed"

            by_conv = {cid: (model, opts) for cid, model, opts in captured}
            assert by_conv[c1["id"]] == ("gpt-5.4", {"reasoningEffort": "xhigh"})
            assert by_conv[c2["id"]] == ("gpt-4o-mini", {})

            # Verify original workflow template in DB is completely unchanged
            with db_read() as db:
                nodes = json.loads(db.execute("SELECT nodes_json FROM workflows WHERE id=?", (wf["id"],)).fetchone()[0])
            agent_node = next(n for n in nodes if n["id"] == "n_agent")
            assert agent_node["data"]["modelId"] == "gpt-4o-mini"
            assert agent_node["data"].get("providerOptions") is None

            # Verify workflow node execution did not inject duplicate prompt system messages into chat
            c1_messages = client.get(f"/api/conversations/{c1['id']}/messages").json()["messages"]
            system_texts = [
                "".join(p.get("content", "") for p in m["parts"] if p.get("type") == "text")
                for m in c1_messages
                if m["role"] == "system"
            ]
            assert not any(text.strip() == "go" for text in system_texts)
    finally:
        close_db()
