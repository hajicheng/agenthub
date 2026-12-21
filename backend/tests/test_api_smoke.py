from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db.client import close_db, init_db
from app.main import app
from app.services.artifact_service import create_artifact


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch):
    base_tmp = Path(__file__).resolve().parent.parent / ".pytest_tmp"
    base_tmp.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base_tmp) as td:
        data_dir = Path(td) / ".agenthub-data"
        monkeypatch.setenv("AGENTHUB_DATA_DIR", str(data_dir))
        close_db()
        init_db()
        with TestClient(app) as c:
            yield c
        close_db()


def test_health_platform_settings(client: TestClient):
    assert client.get("/health").json() == {"status": "ok"}
    plat = client.get("/api/platform").json()
    assert plat["platform"] in ("windows", "darwin", "linux")

    s0 = client.get("/api/settings").json()["settings"]
    assert s0["id"] == "singleton"
    assert s0["companionMode"] == "off"

    s1 = client.patch("/api/settings", json={"deepseekApiKey": "sk-test-123"}).json()["settings"]
    assert s1["deepseekApiKey"] == "sk-test-123"


def test_agents_crud(client: TestClient):
    res = client.get("/api/agents").json()
    assert len(res["agents"]) == 5
    assert any(a["id"] == "ag_orchestrator" for a in res["agents"])

    # Builtin cannot be deleted
    r_del = client.delete("/api/agents/ag_pm")
    assert r_del.status_code == 400

    # Create custom agent
    created = client.post(
        "/api/agents",
        json={
            "name": "Test Bot",
            "avatar": "🧪",
            "description": "Test agent",
            "capabilities": ["testing"],
            "systemPrompt": "You are a test bot.",
            "adapterName": "custom",
            "modelProvider": "deepseek",
            "modelId": "deepseek-chat",
            "toolNames": ["fs_read"],
        },
    )
    assert created.status_code == 201
    aid = created.json()["agent"]["id"]

    # Update agent
    upd = client.patch(f"/api/agents/{aid}", json={"name": "Test Bot 2"})
    assert upd.status_code == 200
    assert upd.json()["agent"]["name"] == "Test Bot 2"

    # Delete custom agent
    assert client.delete(f"/api/agents/{aid}").status_code == 200


def test_conversation_fs_messages_search_and_artifacts(client: TestClient):
    # Create a mock agent directly in DB via API? adapterName enum in POST allows custom/claude-code/codex;
    # update or insert mock agent directly for testing MockAdapter end-to-end
    from app.db.client import db_tx

    with db_tx() as conn:
        conn.execute(
            """INSERT INTO agents (
                id, name, avatar, description, capabilities, system_prompt,
                adapter_name, model_provider, model_id, api_key, api_base_url,
                tool_names, is_builtin, is_orchestrator, supports_vision, created_at
            ) VALUES (
                'ag_mock', 'Mock Bot', '🤖', 'Mock', '[]', 'Mock prompt',
                'mock', NULL, NULL, NULL, NULL, '[]', 0, 0, 0, ?
            )""",
            (int(time.time() * 1000),),
        )

    conv_res = client.post("/api/conversations", json={"mode": "single", "agentIds": ["ag_mock"]})
    assert conv_res.status_code == 201
    conv_id = conv_res.json()["conversation"]["id"]

    # Patch title / pin / archive
    assert client.patch(f"/api/conversations/{conv_id}", json={"title": "Renamed"}).json()["conversation"]["title"] == "Renamed"
    assert client.patch(f"/api/conversations/{conv_id}", json={"togglePin": True}).json()["conversation"]["pinnedAt"] is not None
    assert client.patch(f"/api/conversations/{conv_id}", json={"toggleArchive": True}).json()["conversation"]["archived"] is True

    # Workspace fs write/read/listdir + traversal check
    w = client.post(f"/api/conversations/{conv_id}/fs/write", json={"path": "hello.txt", "content": "world"})
    assert w.status_code == 200
    r = client.get(f"/api/conversations/{conv_id}/fs/read", params={"path": "hello.txt"})
    assert r.status_code == 200 and r.json()["content"] == "world"
    ls = client.get(f"/api/conversations/{conv_id}/fs/listdir")
    assert ls.status_code == 200 and any(e["name"] == "hello.txt" for e in ls.json()["entries"])
    bad = client.get(f"/api/conversations/{conv_id}/fs/read", params={"path": "../../etc/passwd"})
    assert bad.status_code == 403

    # Send message to MockAdapter
    sent = client.post(f"/api/conversations/{conv_id}/messages", json={"content": "你好 Mock"})
    assert sent.status_code == 202
    assert len(sent.json()["runIds"]) == 1
    user_msg_id = sent.json()["messageId"]

    # Wait briefly for async mock stream to complete
    for _ in range(40):
        snap = client.get(f"/api/conversations/{conv_id}/messages").json()
        if len(snap["messages"]) >= 2 and snap["messages"][-1]["status"] == "complete":
            break
        time.sleep(0.05)

    snap = client.get(f"/api/conversations/{conv_id}/messages").json()
    assert len(snap["messages"]) >= 2
    assert snap["messages"][-1]["status"] == "complete"
    assert "eventId" in snap

    # Bookmark & Pin
    bm = client.post(f"/api/messages/{user_msg_id}/bookmark", json={"conversationId": conv_id})
    assert bm.status_code == 200 and bm.json()["bookmarked"] is True
    pn = client.post(f"/api/messages/{user_msg_id}/pin", json={"conversationId": conv_id})
    assert pn.status_code == 200 and pn.json()["pinned"] is True

    # Search
    sr = client.get("/api/search", params={"q": "Mock", "fallback": "like"}).json()
    assert sr["ok"] is True and sr["data"]["total"] >= 1

    # Artifacts: create web_app + version + preview + export + deploy
    art = create_artifact(
        conversation_id=conv_id,
        art_type="web_app",
        title="Demo App",
        content={"type": "web_app", "files": {"index.html": "<h1>Hi</h1>"}, "entry": "index.html"},
        created_by_agent_id="ag_mock",
    )
    assert client.get(f"/api/artifacts/{art['id']}").status_code == 200
    assert client.get(f"/api/artifacts/{art['id']}/preview").status_code == 200
    assert client.get(f"/api/artifacts/{art['id']}/export").headers["content-type"] == "application/zip"

    v2 = client.post(
        f"/api/artifacts/{art['id']}/versions",
        json={"content": {"files": {"index.html": "<h1>Hi v2</h1>"}, "entry": "index.html"}},
    )
    assert v2.status_code == 200 and v2.json()["artifact"]["version"] == 2
    assert len(client.get(f"/api/artifacts/{art['id']}/versions").json()["versions"]) == 2

    dep = client.post(f"/api/conversations/{conv_id}/deploy", json={"artifactId": art["id"]})
    assert dep.status_code == 200
    preview_path = dep.json()["deployment"]["previewPath"]
    assert client.get(preview_path).status_code == 200

    # Usage summary & delete conversation
    usage = client.get("/api/usage/summary")
    assert usage.status_code == 200 and "allTime" in usage.json()
    assert client.delete(f"/api/conversations/{conv_id}").status_code == 200


def test_external_instance_binding_and_missing_cli(client):
    endpoint = "/api/providers/instances"
    result = client.post(endpoint, json={"driverKind": "codex", "displayName": "Test Codex",
        "apiKey": "private-test-value", "env": {"PROFILE_TOKEN": "private-test-value"},
        "config": {"binaryPath": "agenthub-missing-cli"}})
    assert result.status_code == 201 and "private-test-value" not in result.text
    instance_id = result.json()["instance"]["id"]
    renamed = client.patch(f"{endpoint}/{instance_id}", json={"displayName": "Renamed Codex"})
    assert renamed.json()["instance"]["displayName"] == "Renamed Codex"
    assert renamed.json()["instance"]["hasApiKey"] is True
    assert client.post(f"{endpoint}/{instance_id}/probe").json()["snapshot"]["status"] == "not_installed"
    assert client.get(endpoint).json()["instances"][0]["lastSnapshot"]["status"] == "not_installed"
    agent = client.post("/api/agents", json={"name": "External", "description": "Test", "systemPrompt": "Hi",
        "adapterName": "external", "providerInstanceId": instance_id, "providerOptions": {"reasoningEffort": "low"}})
    assert agent.status_code == 201
    assert client.delete(f"{endpoint}/{instance_id}").status_code == 200
    saved = next(a for a in client.get("/api/agents").json()["agents"] if a["id"] == agent.json()["agent"]["id"])
    assert saved["providerInstanceId"] is None and saved["providerOptions"] == {"reasoningEffort": "low"}


def test_codex_probe_reports_unauthenticated(client, monkeypatch):
    import sys

    from app.adapters.external.drivers import DRIVERS

    class Unauthenticated:
        user_agent = "codex/fixture"

        async def call(self, method, params=None):
            assert method == "account/read"
            return {"account": None, "requiresOpenaiAuth": True}

        async def close(self):
            pass

    async def open_client(instance, cwd, env):
        return Unauthenticated()

    monkeypatch.setattr(DRIVERS["codex"], "open", open_client)
    url = "/api/providers/instances"
    created = client.post(url, json={"driverKind": "codex", "displayName": "Fixture",
                                    "config": {"binaryPath": sys.executable}})
    instance_id = created.json()["instance"]["id"]
    snapshot = client.post(f"{url}/{instance_id}/probe").json()["snapshot"]
    assert snapshot["status"] == "unauthenticated" and snapshot["auth"]["authMethods"]


def test_acp_agent_streams_writes_and_resumes(client):
    import sys
    from app.db.client import db_tx

    fixture = Path(__file__).parent / "fixtures/external/acp_replay.py"
    config = {"acpCommand": sys.executable, "launchArgs": [str(fixture)]}
    provider = client.post("/api/providers/instances", json={"driverKind": "acp-registry",
                           "displayName": "Fixture ACP", "config": config}).json()["instance"]
    snapshot = client.post(f"/api/providers/instances/{provider['id']}/probe").json()["snapshot"]
    assert snapshot["status"] == "ready" and snapshot["models"] == [{"id": "fixture", "name": "Fixture", "isDefault": True}]
    endpoint = f"/api/providers/instances/{provider['id']}/auth"
    start = client.post(endpoint + "/start", json={"method": "fixture-auth"})
    assert start.status_code == 200 and start.json()["status"] == "pending"
    for _ in range(40):
        completed = client.post(endpoint + "/complete")
        if completed.json().get("status") != "pending":
            break
        time.sleep(0.05)
    assert completed.json()["snapshot"]["status"] == "ready"
    agent = client.post("/api/agents", json={"name": "Fixture ACP", "description": "Fixture", "systemPrompt": "Hi",
        "adapterName": "external", "providerInstanceId": provider["id"]}).json()["agent"]
    conv = client.post("/api/conversations", json={"mode": "single", "agentIds": [agent["id"]]}).json()["conversation"]
    with db_tx() as db:
        db.execute("UPDATE conversations SET approval_mode='full' WHERE id=?", (conv["id"],))
    url = f"/api/conversations/{conv['id']}"
    for expected in ("started", "resumed"):
        sent = client.post(url + "/messages", json={"content": "hi"})
        assert sent.status_code == 202
        run_id = sent.json()["runIds"][0]
        for _ in range(140):
            message = client.get(url + "/messages").json()["messages"][-1]
            with db_tx() as db:
                run_state = db.execute("SELECT state FROM agent_runs WHERE id=?", (run_id,)).fetchone()[0]
            if message["role"] == "agent" and message["status"] != "streaming" and run_state != "running":
                break
            time.sleep(0.05)
        assert [p for p in message["parts"] if p["type"] == "text"] == [{"type": "text", "content": expected}]
        with db_tx() as db:
            usage = db.execute("SELECT usage FROM agent_runs WHERE id=?", (run_id,)).fetchone()[0]
            assert json.loads(usage) == {
                "inputTokens": 12,
                "outputTokens": 4,
                "cacheReadTokens": 0,
                "cacheCreationTokens": 0,
                "lastInputTokens": 12,
                "model": "acp-registry",
            }
        assert message["usage"] == {"inputTokens": 12, "outputTokens": 4, "cacheReadTokens": 0}
    assert "written through sandbox" in client.get(url + "/fs/read", params={"path": "acp-replay.txt"}).text


def test_acp_instance_rejects_invalid_registry_segments(client):
    endpoint = "/api/providers/instances"
    body = {"driverKind": "acp-registry", "displayName": "Test", "config": {"acpAgentId": "../escape"}}
    assert client.post(endpoint, json=body).status_code == 422
    body["config"] = {"acpAgentId": "custom-agent", "acpVersion": "1.0.0"}
    created = client.post(endpoint, json=body)
    assert created.status_code == 201
    identifier = created.json()["instance"]["id"]
    assert client.patch(f"{endpoint}/{identifier}", json={"config": {"acpVersion": "../escape"}}).status_code == 422


def test_antigravity_cli_login_targets_the_runtime_profile(client):
    endpoint = "/api/providers/instances"
    created = client.post(endpoint, json={"driverKind": "antigravity", "displayName": "Test"})
    instance_id = created.json()["instance"]["id"]
    login = client.post(f"{endpoint}/{instance_id}/auth/start", json={"method": "cli_login"})
    assert login.status_code == 200
    result = login.json()
    profile = result["environment"]["GEMINI_HOME"]
    assert result["argv"] == ["agy", "acp", "--gemini-dir", profile, "--app-data-dir", "antigravity-acp", "--login"]
    assert Path(profile).parent == Path(result["environment"]["HOME"])
    assert result["environment"]["AGY_ACP_FORCE_FILE_STORAGE"] == "1"


def test_sandbox_workspace_with_stale_root_is_recovered_on_startup(client):
    from app.config import get_workspaces_root
    from app.db.client import db_tx

    result = client.post("/api/conversations", json={"mode": "single", "agentIds": ["ag_pm"]})
    assert result.status_code == 201
    conversation_id = result.json()["conversation"]["id"]
    current_root = get_workspaces_root() / conversation_id
    (current_root / "kept.txt").write_text("existing work", encoding="utf-8")
    stale_root = current_root.parent.parent / "old-install" / "workspaces" / conversation_id
    with db_tx() as conn:
        conn.execute(
            "UPDATE workspaces SET root_path = ? WHERE conversation_id = ?",
            (str(stale_root), conversation_id),
        )
    close_db()
    init_db()

    result = client.get(f"/api/conversations/{conversation_id}/fs/listdir", params={"path": "."})
    assert result.status_code == 200
    assert [entry["name"] for entry in result.json()["entries"]] == ["kept.txt"]

def test_external_codex_conversation_resumes_after_process_restart(client, monkeypatch):
    import sys
    from app.adapters.external.drivers import CodexAppServerClient
    from app.db.client import db_read
    from app.services.external_sessions import external_sessions

    spawn = CodexAppServerClient.start
    fixture = Path(__file__).parent / "fixtures/external/replay_server.py"

    async def replay(command, cwd, env):
        return await spawn([sys.executable, str(fixture)], cwd, env)

    monkeypatch.setattr(CodexAppServerClient, "start", replay)
    instance = client.post("/api/providers/instances", json={"driverKind": "codex", "displayName": "Replay",
                           "config": {"binaryPath": sys.executable}})
    agent = client.post("/api/agents", json={"name": "Replay", "description": "Replay", "systemPrompt": "Hi",
        "adapterName": "external", "providerInstanceId": instance.json()["instance"]["id"]}).json()["agent"]
    conv = client.post("/api/conversations", json={"mode": "single", "agentIds": [agent["id"]]}).json()["conversation"]
    url = f"/api/conversations/{conv['id']}"
    for expected in ("started", "resumed"):
        assert client.post(url + "/messages", json={"content": "hello"}).status_code == 202
        for _ in range(150):
            messages = client.get(url + "/messages").json()["messages"]
            if messages[-1]["role"] == "agent" and messages[-1]["status"] == "complete":
                break
            time.sleep(0.05)
        parts = messages[-1]["parts"]
        assert [part["type"] for part in parts] == ["text", "tool_use", "tool_result", "text"]
        assert [part["content"] for part in parts if part["type"] == "text"] == [expected, "done"]
        for _ in range(100):
            if not external_sessions.active:
                break
            time.sleep(0.05)
        assert not external_sessions.active
        client.portal.call(external_sessions.close, conv["id"])
    with db_read() as db:
        assert db.execute("SELECT native_thread_id FROM provider_sessions").fetchone()[0] == "thread-fixture"
    assert client.delete(url).status_code == 200
    with db_read() as db:
        assert not db.execute("SELECT 1 FROM provider_sessions").fetchone()


@pytest.mark.parametrize("mode", ["inline", "injected", "pending", "exhausted"])
def test_codex_shared_history_after_mention(client, monkeypatch, mode):
    import sys
    from app.adapters.external.drivers import CodexAppServerClient
    from app.db.client import db_read, db_tx

    spawn = CodexAppServerClient.start
    call = CodexAppServerClient.call
    prompts = []
    injections = []
    starts = []

    async def replay(command, cwd, env):
        fixture = Path(__file__).parent / "fixtures/external/replay_server.py"
        return await spawn([sys.executable, str(fixture)], cwd, env)

    async def capture(self, method, params=None, timeout=30):
        if method == "thread/start":
            result = await call(self, method, params, timeout)
            starts.append(result)
            if len(starts) > 1:
                result["thread"]["id"] = "fresh-thread"
            return result
        if method == "thread/inject_items" and mode != "inline":
            injections.append(json.dumps(params, ensure_ascii=False))
            return {}
        if method == "turn/start":
            if mode == "exhausted" and not prompts:
                self.notifications.put_nowait({"method": "thread/tokenUsage/updated", "params": {
                    "tokenUsage": {"last": {"totalTokens": 31000}, "modelContextWindow": 32000}
                }})
            prompts.append(json.dumps(params["input"], ensure_ascii=False))
        return await call(self, method, params, timeout)

    monkeypatch.setattr(CodexAppServerClient, "start", replay)
    monkeypatch.setattr(CodexAppServerClient, "call", capture)
    monkeypatch.setattr("app.adapters.mock_adapter._pick_script", lambda _: [
        {"kind": "thinking", "content": "private-thought"},
        {"kind": "text", "content": "FDE-answer"},
    ])
    instance = client.post("/api/providers/instances", json={"driverKind": "codex", "displayName": "Replay",
                           "config": {"binaryPath": sys.executable}}).json()["instance"]
    codex = client.post("/api/agents", json={"name": "Replay", "description": "Replay", "systemPrompt": "Hi",
        "adapterName": "external", "providerInstanceId": instance["id"]}).json()["agent"]
    peer = client.post("/api/agents", json={"name": "DeepSeek Harness", "description": "Test",
        "systemPrompt": "Hi", "adapterName": "mock"}).json()["agent"]
    conv = client.post("/api/conversations", json={"mode": "single", "agentIds": [codex["id"]]}).json()["conversation"]
    url = f"/api/conversations/{conv['id']}/messages"

    def send(agent, text):
        client.post(url, json={"content": text, "mentionedAgentIds": [agent["id"]]}).raise_for_status()
        for _ in range(150):
            last = client.get(url).json()["messages"][-1]
            if last["role"] == "agent" and last["status"] == "complete":
                assert last["agentId"] == agent["id"]
                return
            time.sleep(0.05)
        pytest.fail(str(last))

    send(codex, "Explain FDE")
    send(peer, "Evaluate that")
    if mode == "pending":
        state = {"status": "pending"}
        with db_tx() as db:
            db.execute("UPDATE provider_sessions SET runtime_options_json=? WHERE conversation_id=?",
                       (json.dumps({"_handoff": state}), conv["id"]))
    send(codex, "Any additions?")
    history = prompts[-1] if mode == "inline" else injections[-1]
    assert "FDE-answer" in history and "DeepSeek Harness" in history and "Evaluate that" in history
    assert "private-thought" not in history
    assert ("Explain FDE" in history) == (mode in ("pending", "exhausted"))
    assert ("FDE-answer" in prompts[-1]) == (mode == "inline")
    with db_read() as db:
        row = db.execute("SELECT native_thread_id,runtime_options_json FROM provider_sessions WHERE conversation_id=?",
                         (conv["id"],)).fetchone()
        assert (row[0] == "fresh-thread") == (mode in ("pending", "exhausted"))
        state = json.loads(row[1])["_handoff"]
        assert state["status"] == ("inline" if mode == "inline" else "injected")
        assert state["cursor"] in state["selected"]
    send(codex, "Continue")
    assert "FDE-answer" not in prompts[-1]
    assert len(injections) == (0 if mode == "inline" else 1)


def test_long_chat_shares_one_summary_and_retains_recent_originals(client, monkeypatch):
    from app.adapters.custom_adapter import CustomAgentAdapter
    from app.adapters.mock_adapter import MockAdapter
    from app.db.client import db_read

    monkeypatch.setenv("AGENTHUB_HISTORY_TOKENS", "1024")
    monkeypatch.setenv("AGENTHUB_SUMMARY_PROVIDER", "local")
    monkeypatch.setattr("app.adapters.mock_adapter._pick_script", lambda _: [
        {"kind": "text", "content": "agent response"},
    ])
    seen = []
    stream = MockAdapter.stream

    async def record(self, inp, abort_event):
        seen.append(inp)
        async for event in stream(self, inp, abort_event):
            yield event

    monkeypatch.setattr(CustomAgentAdapter, "stream", record)
    agents = [client.post("/api/agents", json={
        "name": name, "adapterName": "custom", "description": "Test", "systemPrompt": "Hi",
        "modelProvider": "deepseek", "modelId": "test-model", "toolNames": tools,
    }).json()["agent"]["id"] for name, tools in (("Alpha", []), ("Beta", ["search_chat_history", "fs_list"]))]
    cid = client.post("/api/conversations", json={"mode": "single", "agentIds": agents[:1]}).json()["conversation"]["id"]
    url = f"/api/conversations/{cid}"

    def send(text, agent):
        result = client.post(url + "/messages", json={"content": text, "mentionedAgentIds": [agent]})
        result.raise_for_status()
        for _ in range(200):
            with db_read() as db:
                status = db.execute("SELECT status FROM agent_runs WHERE id=?", (result.json()["runIds"][0],)).fetchone()[0]
            if status == "complete":
                return result.json()["messageId"]
            time.sleep(0.03)
        pytest.fail(status)

    first = send("original choice SQLite " + "x" * 2350, agents[0])
    send("recent question", agents[1])
    send("what did Beta say?", agents[0])
    send("what did Alpha say?", agents[1])
    for inp in seen[-2:]:
        assert first in inp.system_prompt and "Alpha" in inp.system_prompt and agents[0] in inp.system_prompt
        assert inp.tool_names.count("search_chat_history") == 1
        assert ("fs_list" in inp.tool_names) == (inp.agent_id == agents[1])
        assert "read_agent_output" not in inp.tool_names
        assert "recent question" in str(inp.history) and "original choice" not in str(inp.history)
    assert "Beta" in str(seen[-2].history)
    with db_read() as db:
        assert db.execute("SELECT count(*) FROM conversation_context_summaries WHERE conversation_id=?", (cid,)).fetchone()[0] == 1
    result = client.post(url + "/compact")
    result.raise_for_status()
    assert result.json()["message"]["role"] == "system"
    assert first in result.json()["summary"]["summary"]
    hits = client.get("/api/search", params={"q": "SQLite", "conversationId": cid}).json()["data"]["hits"]
    assert hits[0]["messageId"] == first


def test_compaction_settings_roundtrip_and_validation(client):
    config = {"provider": "deepseek", "model": "summary-test", "maxTokens": 1500,
              "thresholdPercent": 55, "fallbackLocal": False}
    url = "/api/settings"

    def patch(value):
        return client.patch(url, json={"guardrailsConfig": {"compaction": value}})

    assert patch(config).status_code == 200
    for invalid in ({"model": "  "}, {"provider": "missing"}, {"thresholdPercent": 39},
                    {"maxTokens": 8001}, {"fallbackLocal": "false"}):
        assert patch({**config, **invalid}).status_code == 400
    assert client.get(url).json()["settings"]["guardrailsConfig"]["compaction"] == config
