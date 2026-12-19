import asyncio
import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.adapters.external.adapter import ExternalProviderAdapter
from app.adapters.types import AdapterInput
from app.db.client import close_db, db_tx, init_db
from app.main import app
from app.services.external_sessions import ExternalSessionManager
from app.services.provider_instances import NewInstance


def _make_input(kind: str, client: object, *, model_id: str | None = None) -> AdapterInput:
    inp = AdapterInput("ag_ext", "conv_ext", "run_ext", "hello", ".", "sys", None, None, model_id, [])
    inp.external_session = SimpleNamespace(
        client=client,
        instance=NewInstance(driverKind=kind, displayName=kind),
        native_thread=None,
        instance_id="pi_test",
    )
    inp.provider_events = asyncio.Queue()
    inp.mcp_server = SimpleNamespace(token="mcp-token")
    inp.mcp_url = "http://127.0.0.1/mcp"
    inp.external_message_id = "msg_ext"
    return inp


async def test_codex_accumulates_multi_step_usage_and_emits_model_and_message_usage():
    recorded_limits: list[object] = []

    class FakeCodexClient:
        def __init__(self) -> None:
            self.notifications: asyncio.Queue = asyncio.Queue()

        async def call(self, method: str, params: dict, **kwargs):
            if method == "thread/start":
                return {"thread": {"id": "thr_codex_1", "model": "gpt-5.3-codex"}}
            if method == "turn/start":
                for m, p in [
                    (
                        "thread/tokenUsage/updated",
                        {
                            "threadId": "thr_codex_1",
                            "turnId": "turn_1",
                            "tokenUsage": {
                                "last": {"inputTokens": 100, "outputTokens": 20, "cachedInputTokens": 30},
                                "total": {"inputTokens": 500, "outputTokens": 80, "cachedInputTokens": 100},
                            },
                        },
                    ),
                    # Duplicate notification with unchanged total should not double count
                    (
                        "thread/tokenUsage/updated",
                        {
                            "threadId": "thr_codex_1",
                            "turnId": "turn_1",
                            "tokenUsage": {
                                "last": {"inputTokens": 100, "outputTokens": 20, "cachedInputTokens": 30},
                                "total": {"inputTokens": 500, "outputTokens": 80, "cachedInputTokens": 100},
                            },
                        },
                    ),
                    # Second model step in same turn
                    (
                        "thread/tokenUsage/updated",
                        {
                            "threadId": "thr_codex_1",
                            "turnId": "turn_1",
                            "tokenUsage": {
                                "last": {"inputTokens": 150, "outputTokens": 40, "cachedInputTokens": 50},
                                "total": {"inputTokens": 650, "outputTokens": 120, "cachedInputTokens": 150},
                            },
                        },
                    ),
                    ("account/rateLimits/updated", {"rateLimits": {"primary": {"usedPercent": 22}}}),
                    ("item/agentMessage/delta", {"itemId": "i1", "delta": "done"}),
                    ("turn/completed", {"turn": {"id": "turn_1", "status": "completed"}}),
                ]:
                    self.notifications.put_nowait({"method": m, "params": p})
                return {"turn": {"id": "turn_1"}}
            return {}

    inp = _make_input("codex", FakeCodexClient())
    inp.record_usage = recorded_limits.append
    events = [ev async for ev in ExternalProviderAdapter().stream(inp, asyncio.Event())]

    run_usages = [ev["usage"] for ev in events if ev["type"] == "run.usage"]
    assert len(run_usages) == 2
    assert run_usages[-1] == {
        "inputTokens": 250,
        "outputTokens": 60,
        "cacheReadTokens": 80,
        "cacheCreationTokens": 0,
        "lastInputTokens": 150,
        "model": "gpt-5.3-codex",
    }

    msg_usages = [ev for ev in events if ev["type"] == "message.usage"]
    assert len(msg_usages) == 1
    assert msg_usages[0]["messageId"] == "msg_ext"
    assert msg_usages[0]["usage"] == {"inputTokens": 250, "outputTokens": 60, "cacheReadTokens": 80}
    assert events[-1]["type"] == "message.end"
    assert recorded_limits == [{"rateLimits": {"primary": {"usedPercent": 22}}}]


async def test_claude_code_cli_extracts_model_and_model_usage():
    class FakeClaudeClient:
        def __init__(self) -> None:
            self.notifications: asyncio.Queue = asyncio.Queue()

        async def call(self, method: str, params: dict, **kwargs):
            if method == "thread.ensure":
                return {"id": "thr_claude_1"}
            if method == "turn.start":
                for p in [
                    {
                        "type": "stream_event",
                        "event": {"type": "message_start", "message": {"id": "m1", "model": "claude-sonnet-4-5"}},
                    },
                    {
                        "type": "stream_event",
                        "event": {"type": "content_block_delta", "index": 0, "delta": {"text": "ok"}},
                    },
                    {
                        "type": "result",
                        "subtype": "success",
                        "usage": {},
                        "modelUsage": {
                            "claude-sonnet-4-5": {
                                "inputTokens": 120,
                                "outputTokens": 45,
                                "cacheReadInputTokens": 300,
                                "cacheCreationInputTokens": 10,
                            }
                        },
                    },
                ]:
                    self.notifications.put_nowait({"method": "runtime.event", "params": p})
                return {}
            return {}

    inp = _make_input("claude-code-cli", FakeClaudeClient())
    events = [ev async for ev in ExternalProviderAdapter().stream(inp, asyncio.Event())]

    run_usages = [ev["usage"] for ev in events if ev["type"] == "run.usage"]
    assert len(run_usages) == 1
    assert run_usages[0]["model"] == "claude-sonnet-4-5"
    assert run_usages[0]["inputTokens"] == 120
    assert run_usages[0]["outputTokens"] == 45
    assert run_usages[0]["cacheReadTokens"] == 300
    assert run_usages[0]["cacheCreationTokens"] == 10
    assert any(ev["type"] == "message.usage" for ev in events)
    assert events[-1]["type"] == "message.end"


async def test_muse_empty_result_does_not_overwrite_streamed_usage():
    class FakeMuseClient:
        def __init__(self) -> None:
            self.notifications: asyncio.Queue = asyncio.Queue()

        async def call(self, method: str, params: dict, **kwargs):
            if method == "thread.ensure":
                return {"id": "thr_muse_1"}
            if method == "turn.start":
                for p in [
                    {"type": "usage", "usage": {"inputTokens": 80, "outputTokens": 25}},
                    {"type": "text_delta", "text": "hello"},
                    {"type": "result", "turnId": "t1", "usage": {}},
                ]:
                    self.notifications.put_nowait({"method": "runtime.event", "params": p})
                return {}
            return {}

    inp = _make_input("muse", FakeMuseClient(), model_id="muse-1")
    events = [ev async for ev in ExternalProviderAdapter().stream(inp, asyncio.Event())]

    run_usages = [ev["usage"] for ev in events if ev["type"] == "run.usage"]
    assert len(run_usages) == 1
    assert run_usages[0]["inputTokens"] == 80
    assert run_usages[0]["outputTokens"] == 25
    assert run_usages[0]["model"] == "muse-1"


def test_external_session_manager_merges_claude_rate_limit_windows():
    mgr = ExternalSessionManager()
    mgr.record_usage("pi_1", {"status": "allowed", "rateLimitType": "five_hour", "utilization": 0.2})
    mgr.record_usage("pi_1", {"status": "allowed_warning", "rateLimitType": "seven_day", "utilization": 0.85})

    stored = mgr.usage["pi_1"]
    assert set(stored["rateLimitsByType"].keys()) == {"five_hour", "seven_day"}
    assert stored["rateLimitsByType"]["five_hour"]["utilization"] == 0.2
    assert stored["rateLimitsByType"]["seven_day"]["utilization"] == 0.85


def test_usage_summary_recovers_historical_external_runs_without_model(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    close_db()
    init_db()
    now = int(time.time() * 1000)
    try:
        with TestClient(app) as client:
            inst = client.post(
                "/api/providers/instances",
                json={"driverKind": "codex", "displayName": "My Codex"},
            ).json()["instance"]
            agent = client.post(
                "/api/agents",
                json={
                    "name": "Codex Worker",
                    "description": "External codex agent",
                    "systemPrompt": "hi",
                    "adapterName": "external",
                    "providerInstanceId": inst["id"],
                    "modelId": "gpt-5.3-codex",
                },
            ).json()["agent"]
            conv = client.post(
                "/api/conversations",
                json={"title": "Codex Usage Conv", "mode": "single", "agentIds": [agent["id"]]},
            ).json()["conversation"]

            with db_tx() as conn:
                # Historical run missing `model` key in usage JSON
                conn.execute(
                    """INSERT INTO agent_runs (id, conversation_id, agent_id, status, usage, started_at, finished_at)
                       VALUES (?, ?, ?, 'complete', ?, ?, ?)""",
                    (
                        "run_hist_codex",
                        conv["id"],
                        agent["id"],
                        json.dumps({"inputTokens": 300, "outputTokens": 100, "cacheReadTokens": 50, "cacheCreationTokens": 0}),
                        now,
                        now + 500,
                    ),
                )

            summary = client.get("/api/usage/summary").json()
            assert summary["allTime"]["totalTokens"] == 450
            assert any(m["model"] == "gpt-5.3-codex" and m["totalTokens"] == 450 for m in summary["byModel"])
            agent_entry = next(a for a in summary["byAgent"] if a["agentId"] == agent["id"])
            assert agent_entry["driverKind"] == "codex"
            assert agent_entry["totalTokens"] == 450
    finally:
        close_db()
