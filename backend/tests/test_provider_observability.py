import asyncio
import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app import observability
from app.adapters.external.adapter import ExternalProviderAdapter
from app.adapters.types import AdapterInput
from app.routers import providers as providers_router
from app.services.provider_instances import NewInstance, provider_instances
from app.services.provider_mcp import AgentHubLocalMcpServer
from app.tools.types import ToolContext, ToolResult


class FakeSpan:
    def __init__(self, name: str, as_type: str, kwargs: dict) -> None:
        self.name = name
        self.as_type = as_type
        self.kwargs = kwargs
        self.updates: list[dict] = []
        self.ended = False

    def update(self, **kwargs) -> None:
        self.updates.append(kwargs)

    def end(self) -> None:
        self.ended = True


class FakeLangfuse:
    def __init__(self) -> None:
        self.spans: list[FakeSpan] = []

    def start_observation(self, *, name: str, as_type: str, **kwargs) -> FakeSpan:
        span = FakeSpan(name, as_type, kwargs)
        self.spans.append(span)
        return span

    @contextmanager
    def start_as_current_observation(self, *, name: str, as_type: str, **kwargs):
        span = FakeSpan(name, as_type, kwargs)
        self.spans.append(span)
        try:
            yield span
        finally:
            span.ended = True


@pytest.fixture
def fake_langfuse(monkeypatch):
    client = FakeLangfuse()
    fake_tracing = lambda: (client, SimpleNamespace(force_flush=lambda **_: True))
    fake_tracing.cache_clear = lambda: None
    monkeypatch.setattr(observability, "_get_tracing", fake_tracing)
    monkeypatch.setattr(observability, "propagate_attributes", lambda **_: _noop_ctx())
    return client


@contextmanager
def _noop_ctx():
    yield


@pytest.mark.parametrize("capture_content", [False, True])
async def test_provider_turn_span_records_usage_and_redacts_secrets(fake_langfuse, monkeypatch, capture_content):
    monkeypatch.setenv("LANGFUSE_CAPTURE_CONTENT", "true" if capture_content else "false")
    secret_key = "sk-provider-secret-9999999999"
    mcp_token = "mcp-secret-token-8888888888"

    class FakeClient:
        def __init__(self) -> None:
            self.notifications: asyncio.Queue = asyncio.Queue()

        async def call(self, method: str, params: dict, **kwargs):
            if method == "thread.ensure":
                return {"id": "thr_obs_1"}
            if method == "turn.start":
                self.notifications.put_nowait({
                    "method": "runtime.event",
                    "params": {"type": "text_delta", "text": f"reply with {secret_key} and {mcp_token}"},
                })
                self.notifications.put_nowait({
                    "method": "runtime.event",
                    "params": {"type": "result", "usage": {"inputTokens": 42, "outputTokens": 18, "cacheReadTokens": 5}},
                })
                return {}
            return {}

    inp = AdapterInput("ag", "conv_obs", "run_obs", f"prompt with {secret_key}", ".", "sys", None, None, "cursor-fast", [])
    inp.external_session = SimpleNamespace(
        client=FakeClient(),
        instance=NewInstance(driverKind="cursor", displayName="Cursor", apiKey=secret_key, env={"CUSTOM_SECRET": "env-sec-123456"}),
        native_thread=None,
        instance_id="pi_obs",
    )
    inp.provider_events = asyncio.Queue()
    inp.mcp_server = SimpleNamespace(token=mcp_token)
    inp.mcp_url = "http://127.0.0.1/mcp"
    inp.external_message_id = "msg_obs"

    events = [ev async for ev in ExternalProviderAdapter().stream(inp, asyncio.Event())]
    assert events[-1]["type"] == "message.end"

    turn_spans = [s for s in fake_langfuse.spans if s.name == "provider.turn"]
    assert len(turn_spans) == 1
    span = turn_spans[0]
    assert span.as_type == "generation" and span.ended
    merged = {}
    for upd in span.updates:
        merged.update(upd)
    assert merged["metadata"]["native_thread_id"] == "thr_obs_1"
    assert merged["metadata"]["driver_kind"] == "cursor"
    assert merged["usage_details"] == {"input": 42, "output": 18, "cache_read_input_tokens": 5, "cache_creation_input_tokens": 0}
    if capture_content:
        serialized = json.dumps({"input": merged["input"], "output": merged["output"]})
        assert secret_key not in serialized
        assert mcp_token not in serialized
        assert "[redacted]" in serialized
    else:
        assert "input" not in merged and "output" not in merged


async def test_provider_mcp_call_span_redacts_token(fake_langfuse, monkeypatch, tmp_path):
    monkeypatch.setenv("LANGFUSE_CAPTURE_CONTENT", "true")
    ctx = ToolContext("conv_mcp", str(tmp_path), "agent_1", "run_mcp", asyncio.Event())
    server = AgentHubLocalMcpServer(ctx, None, lambda *a, **kw: None)

    async def fake_authorize(name, args, step, allow_edits=True):
        return ToolResult(ok=True, value={"note": f"leaked {server.token}"})

    server.authorize = fake_authorize
    result = await server.call("read_artifact", {"artifactId": f"id-{server.token}"})
    assert result["isError"] is False

    mcp_spans = [s for s in fake_langfuse.spans if s.name == "provider.mcp.call"]
    assert len(mcp_spans) == 1
    span = mcp_spans[0]
    assert span.as_type == "tool" and span.ended
    merged = {}
    for upd in span.updates:
        merged.update(upd)
    assert merged["metadata"]["tool_name"] == "read_artifact"
    assert merged["metadata"]["status"] == "complete"
    serialized = json.dumps({"input": merged["input"], "output": merged["output"]})
    assert server.token not in serialized
    assert "[redacted]" in serialized


async def test_provider_probe_span_emits_metadata_and_redacts_secrets(fake_langfuse, monkeypatch, tmp_path):
    monkeypatch.setenv("LANGFUSE_CAPTURE_CONTENT", "true")
    secret = "sk-probe-secret-7777777777"
    saved = provider_instances.save(NewInstance(driverKind="opencode", displayName="ProbeOC", apiKey=secret))
    try:
        class FakeProbeDriver:
            async def open(self, instance, cwd, env):
                return SimpleNamespace(close=self._close)

            async def _close(self):
                return None

            async def probe(self, client, cwd, instance):
                return {
                    "auth": {"authenticated": True, "authMethods": []},
                    "models": [{"id": "m1", "name": "M1"}],
                    "statusMessage": f"ok {secret}",
                }

        monkeypatch.setitem(providers_router.DRIVERS, "opencode", FakeProbeDriver())
        res = await providers_router.probe(saved["id"], providers_router.ProbeRequest(cwd=str(tmp_path)))
        assert res["snapshot"]["status"] == "ready"

        probe_spans = [s for s in fake_langfuse.spans if s.name == "provider.probe"]
        assert len(probe_spans) == 1
        span = probe_spans[0]
        assert span.as_type == "span" and span.ended
        merged = {}
        for upd in span.updates:
            merged.update(upd)
        assert merged["metadata"]["instance_id"] == saved["id"]
        assert merged["metadata"]["probe_status"] == "ready"
        assert merged["metadata"]["model_count"] == 1
        serialized = json.dumps(merged)
        assert secret not in serialized
        assert "[redacted]" in serialized
    finally:
        provider_instances.delete(saved["id"])
