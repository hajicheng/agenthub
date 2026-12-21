import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.adapters.external.adapter import ExternalProviderAdapter
from app.adapters.external.drivers import DRIVERS, capabilities
from app.adapters.external.opencode import OpenCodeClient, OpenCodeDriver, OpenCodeServerLedger
from app.adapters.external.pi import PiDriver, PiRpcClient, parse_pi_subagent_lines, split_pi_model_slug, write_pi_mcp_extension
from app.adapters.registry import adapter_registry
from app.adapters.types import AdapterInput
from app.config import REPO_ROOT
from app.services.provider_instances import NewInstance, runtime_env
from app.services.provider_requests import RuntimeRequests
from app.tools.types import ToolResult


def test_all_drivers_registered_and_capabilities():
    expected = {
        "codex", "claude-code-cli", "antigravity", "fx", "kiro", "deepseek-harness", "acp-registry",
        "opencode", "pi", "cursor", "muse", "workbuddy",
    }
    assert set(DRIVERS.keys()) == expected
    for kind in ("opencode", "pi", "cursor", "muse", "workbuddy"):
        assert isinstance(adapter_registry.get_adapter({"adapterName": kind}), ExternalProviderAdapter)
    assert capabilities("opencode")["threads"]["canForkThread"] is True
    assert capabilities("opencode")["turns"]["supportsActiveSteering"] is False
    assert capabilities("pi")["turns"]["supportsActiveSteering"] is True
    assert capabilities("pi")["threads"]["canCompactThread"] is True
    assert capabilities("cursor")["threads"]["canRollbackThread"] is True
    assert capabilities("muse")["threads"]["canCompactThread"] is True


def test_phase3_runtime_env_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    oc_env = runtime_env("pi_oc", NewInstance(driverKind="opencode", displayName="OC", apiKey="oc-key"))
    assert "opencode-home" in oc_env["XDG_CONFIG_HOME"]
    assert oc_env["OPENCODE_API_KEY"] == "oc-key"

    pi_env = runtime_env("pi_pi", NewInstance(driverKind="pi", displayName="Pi", apiKey="pi-key"))
    assert "pi-home" in pi_env["PI_CODING_AGENT_DIR"]
    assert pi_env["PI_API_KEY"] == "pi-key"

    cur_env = runtime_env("pi_cur", NewInstance(driverKind="cursor", displayName="Cur", apiKey="cur-key"))
    assert "cursor-home" in cur_env["CURSOR_CONFIG_DIR"]
    assert cur_env["CURSOR_API_KEY"] == "cur-key"

    muse_env = runtime_env("pi_muse", NewInstance(driverKind="muse", displayName="Muse", apiKey="muse-key"))
    assert "muse-home" in muse_env["MUSE_HOME"]
    assert muse_env["MUSE_NO_AUTO_UPDATE"] == "1"
    assert muse_env["MUSE_API_KEY"] == "muse-key"


def test_opencode_server_ledger_tracks_and_cleans_orphans(tmp_path):
    ledger = OpenCodeServerLedger(tmp_path)
    entry = ledger.track(999999, 43210, ["serve", "--port", "43210"])
    assert entry.is_file()
    # Rewrite ownerPid to a dead PID to verify orphan cleanup
    data = json.loads(entry.read_text(encoding="utf-8"))
    data["ownerPid"] = 999998
    entry.write_text(json.dumps(data), encoding="utf-8")
    cleaned = ledger.cleanup_orphans()
    assert cleaned == 1
    assert not entry.exists()


@pytest.mark.parametrize("prefix", ["/api", ""])
@pytest.mark.parametrize("effort,expected_variant", [("high", "high"), ("unknown", None)])
async def test_opencode_probe_and_stream_replay(prefix, effort, expected_variant):
    state = {
        "permissions": [],
        "questions": [],
        "mcp": [],
        "forked": False,
        "summarized": False,
        "sse_events": [],
    }
    app = FastAPI()

    @app.get(f"{prefix}/global/health")
    async def health():
        return {"healthy": True, "version": "2.1.0"}

    @app.get(f"{prefix}/provider")
    async def providers():
        return {
            "connected": ["anthropic"],
            "all": [{"id": "anthropic", "models": {"claude-sonnet": {"id": "claude-sonnet", "name": "Claude Sonnet", "reasoning": True, "variants": {"high": {}}}}}],
        }

    @app.get(f"{prefix}/command")
    async def commands():
        return [{"name": "review", "description": "Review code"}]

    @app.get(f"{prefix}/usage")
    async def usage():
        return {"window": {"usedPercent": 12}}

    @app.post(f"{prefix}/mcp")
    async def mcp(request: Request):
        state["mcp"].append(await request.json())
        return {"ok": True}

    @app.post(f"{prefix}/session")
    async def create_session():
        return {"id": "oc_sess_1"}

    @app.get(f"{prefix}/session/oc_sess_1")
    async def get_session():
        return {"id": "oc_sess_1"}

    @app.post(f"{prefix}/session/oc_sess_1/fork")
    async def fork_session():
        state["forked"] = True
        return {"id": "oc_sess_fork"}

    @app.post(f"{prefix}/session/oc_sess_1/summarize")
    async def summarize():
        state["summarized"] = True
        return {"ok": True}

    @app.post(f"{prefix}/session/oc_sess_1/prompt_async")
    async def prompt_async(request: Request):
        state["prompt"] = await request.json()
        return JSONResponse({}, status_code=204)

    @app.post(f"{prefix}/permission/perm_1/reply")
    async def reply_perm(request: Request):
        state["permissions"].append(await request.json())
        return {"ok": True}

    @app.post(f"{prefix}/question/q_1/reply")
    async def reply_q(request: Request):
        state["questions"].append(await request.json())
        return {"ok": True}

    @app.get(f"{prefix}/event")
    async def event_stream():
        frames = [
            {"type": "message.part.delta", "properties": {"sessionID": "oc_sess_1", "partID": "p_r", "field": "reasoning", "delta": "thinking..."}},
            {"type": "message.part.delta", "properties": {"sessionID": "oc_sess_1", "partID": "p_t", "field": "text", "delta": "hello opencode"}},
            {"type": "message.part.updated", "properties": {"sessionID": "oc_sess_1", "part": {
                "id": "p_tool", "callID": "call_1", "type": "tool", "tool": "task",
                "state": {"status": "completed", "input": {"description": "Run tests"}, "output": "passed"},
            }}},
            {"type": "todo.updated", "properties": {"sessionID": "oc_sess_1", "todos": [{"content": "Step 1", "status": "completed"}]}},
            {"type": "permission.asked", "properties": {"sessionID": "oc_sess_1", "id": "perm_1", "permission": "bash", "metadata": {"command": "pytest"}}},
            {"type": "question.asked", "properties": {"sessionID": "oc_sess_1", "id": "q_1", "questions": [{"question": "Continue?", "options": [{"label": "Yes"}]}]}},
            {"type": "message.part.updated", "properties": {"sessionID": "oc_sess_1", "part": {
                "id": "step_1", "type": "step-finish", "tokens": {"input": 10, "output": 5, "cache": {"read": 2, "write": 1}},
            }}},
            {"type": "session.idle", "properties": {"sessionID": "oc_sess_1"}},
        ]

        async def gen():
            for frame in frames:
                yield f"data: {json.dumps(frame)}\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    transport = httpx.ASGITransport(app=app)
    http_client = httpx.AsyncClient(transport=transport, base_url="http://opencode.test")
    client = await OpenCodeClient.connect("http://opencode.test", http_client=http_client)
    try:
        instance = NewInstance(driverKind="opencode", displayName="OC", config={"apiBaseUrl": "http://opencode.test"})
        snap = await OpenCodeDriver().probe(client, ".", instance)
        assert snap["installedVersion"] == "2.1.0"
        assert snap["auth"]["authenticated"] is True
        assert snap["models"][0]["id"] == "anthropic/claude-sonnet"
        assert snap["models"][0]["effortLevels"] == ["high"]
        assert snap["slashCommands"][0]["name"] == "review"
        assert await client.usage_limits() == {"window": {"usedPercent": 12}}
        assert await client.fork_session("oc_sess_1") == "oc_sess_fork"
        await client.summarize_session("oc_sess_1")
        assert state["forked"] and state["summarized"]

        async def fake_handler(method, params):
            if method == "runtime.approvalRequest":
                return {"behavior": "allow"}
            if method == "runtime.userQuestion":
                return {"answers": {"Continue?": "Yes"}}
            raise AssertionError(method)

        client.handler = fake_handler
        inp = AdapterInput("ag", "conv", "run", "hi", ".", "sys", None, None, "anthropic/claude-sonnet", [])
        inp.provider_options = {"reasoningEffort": effort}
        inp.external_session = SimpleNamespace(client=client, instance=instance, native_thread=None, instance_id="pi_oc")
        inp.provider_events = asyncio.Queue()
        inp.mcp_server = SimpleNamespace(token="tok")
        inp.mcp_url = "http://127.0.0.1/mcp"
        inp.external_message_id = "msg_1"

        events = [ev async for ev in ExternalProviderAdapter().stream(inp, asyncio.Event())]
        types = [ev["type"] for ev in events]
        assert types[:2] == ["message.start", "provider.session.bound"]
        assert "part.delta" in types
        assert "tool.call" in types and "tool.result" in types
        assert "provider.subagent.updated" in types
        assert "provider.plan.updated" in types
        assert "run.usage" in types
        assert types[-1] == "message.end"
        assert state["prompt"].get("variant") == expected_variant
        assert state["permissions"] == [{"reply": "once"}]
        assert state["questions"] == [{"answers": [["Yes"]]}]
        assert state["mcp"] and state["mcp"][0]["name"] == "agenthub"
    finally:
        await client.close()
        await http_client.aclose()


async def test_pi_strict_lf_framing_and_extension_cleanup(tmp_path):
    ext = write_pi_mcp_extension(tmp_path)
    assert ext.is_file() and "agenthubPiExtension" in ext.read_text(encoding="utf-8")

    # Subprocess emits U+2028/U+2029 inside JSON string — strict LF framer must NOT split it
    script = r"""
import json, sys
for raw in sys.stdin:
    req = json.loads(raw)
    if req["type"] == "get_available_models":
        payload = {"type": "response", "id": req["id"], "command": "get_available_models", "success": True,
                   "data": {"models": [{"provider": "openai", "id": "gpt-5", "name": "GPT\u20285\u2029Pro"}]}}
        sys.stdout.buffer.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        sys.stdout.buffer.flush()
    elif req["type"] == "get_commands":
        payload = {"type": "response", "id": req["id"], "command": "get_commands", "success": True, "data": {"commands": []}}
        sys.stdout.buffer.write((json.dumps(payload) + "\n").encode("utf-8"))
        sys.stdout.buffer.flush()
"""
    client = await PiRpcClient.start([sys.executable, "-c", script], str(REPO_ROOT), {}, extension_path=ext)
    try:
        instance = NewInstance(driverKind="pi", displayName="Pi", config={"binaryPath": sys.executable})
        snap = await PiDriver().probe(client, ".", instance)
        assert snap["models"][0]["id"] == "openai/gpt-5"
        assert "\u2028" in snap["models"][0]["name"] and "\u2029" in snap["models"][0]["name"]
    finally:
        await client.close()
    assert not ext.exists()


async def test_pi_stream_replay_steer_subagent_and_ui_requests():
    script = r"""
import json, sys
def emit(obj):
    sys.stdout.buffer.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()

for raw in sys.stdin:
    req = json.loads(raw)
    t = req.get("type")
    if t == "get_available_models":
        emit({"type": "response", "id": req["id"], "success": True, "data": {"models": [{"provider": "anth", "id": "claude"}]}})
    elif t in ("set_model", "set_thinking_level"):
        emit({"type": "response", "id": req["id"], "success": True, "data": {}})
    elif t == "get_state":
        emit({"type": "response", "id": req["id"], "success": True, "data": {"sessionId": "pi_sess_1"}})
    elif t == "prompt":
        emit({"type": "response", "id": req["id"], "success": True, "data": {}})
        emit({"type": "extension_ui_request", "id": "ui_1", "method": "confirm", "title": "Allow bash?", "message": "echo hi"})
    elif t == "extension_ui_response":
        assert req["id"] == "ui_1" and req["confirmed"] is True
        emit({"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "plan"}})
        emit({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "done"}})
        emit({"type": "tool_execution_start", "toolCallId": "tc1", "toolName": "subagent", "args": {"task": "check"}})
        emit({"type": "tool_execution_update", "toolCallId": "tc1",
              "partialResult": "PI_SUBAGENT_ASYNC_JSON:{\"id\":\"sub1\",\"title\":\"Worker\",\"status\":\"running\"}"})
        emit({"type": "tool_execution_end", "toolCallId": "tc1", "result": "ok", "isError": False})
        emit({"type": "message_end", "message": {"usage": {"input": 7, "output": 3, "cacheRead": 1, "cacheWrite": 0}}})
        emit({"type": "agent_end"})
"""
    client = await PiRpcClient.start([sys.executable, "-c", script], str(REPO_ROOT), {})
    try:
        approved = []

        async def fake_handler(method, params):
            approved.append((method, params))
            return {"behavior": "allow"}

        client.handler = fake_handler
        instance = NewInstance(driverKind="pi", displayName="Pi")
        inp = AdapterInput("ag", "conv", "run", "go", ".", "sys", None, None, "anth/claude", [])
        inp.external_session = SimpleNamespace(client=client, instance=instance, native_thread=None, instance_id="pi_1")
        inp.provider_events = asyncio.Queue()
        inp.provider_options = {"reasoningEffort": "high"}
        inp.mcp_server = SimpleNamespace(token="tok")
        inp.mcp_url = "http://127.0.0.1/mcp"
        inp.external_message_id = "msg_pi"
        recorded_usage = []
        inp.record_usage = recorded_usage.append

        events = [ev async for ev in ExternalProviderAdapter().stream(inp, asyncio.Event())]
        types = [ev["type"] for ev in events]
        assert types[:2] == ["message.start", "provider.session.bound"]
        assert any(ev["type"] == "provider.subagent.updated" and ev["subagentId"] == "sub1" for ev in events)
        assert any(ev["type"] == "run.usage" and ev["usage"]["inputTokens"] == 7 for ev in events)
        assert types[-1] == "message.end"
        assert approved and approved[0][0] == "runtime.approvalRequest"
        assert recorded_usage
    finally:
        await client.close()


def test_pi_helpers():
    assert split_pi_model_slug("openrouter/anthropic/claude-3.5", [{"provider": "openrouter", "id": "anthropic/claude-3.5"}]) == (
        "openrouter", "anthropic/claude-3.5"
    )
    parsed = parse_pi_subagent_lines('log\nPI_SUBAGENT_ASYNC_JSON:{"id":"s1","status":"completed"}\n')
    assert parsed == [{"id": "s1", "status": "completed"}]


class BridgeReplayClient:
    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.notifications: asyncio.Queue = asyncio.Queue()
        self.calls: list[tuple[str, dict]] = []

    async def call(self, method: str, params: dict, **kwargs):
        self.calls.append((method, params))
        if method in ("thread.ensure", "thread.resume"):
            return {"id": f"{self.kind}_thread_1"}
        if method == "turn.start":
            for payload in [
                {"type": "thinking_delta", "text": "hmm"},
                {"type": "text_delta", "text": f"hello from {self.kind}"},
                {"type": "tool_call", "callId": "c1", "toolName": "shell", "args": {"command": "ls"}},
                {"type": "tool_output", "callId": "c1", "chunk": "README.md\n"},
                {"type": "tool_result", "callId": "c1", "result": "README.md", "isError": False},
                {"type": "subagent", "subagentId": "sub_1", "title": "Explorer", "status": "completed"},
                {"type": "plan", "steps": [{"id": "0", "title": "Inspect", "status": "completed"}]},
                {"type": "rate_limit", "rateLimit": {"tier": "pro"}},
                {"type": "result", "turnId": "turn_9", "usage": {"inputTokens": 20, "outputTokens": 10}},
            ]:
                self.notifications.put_nowait({"method": "runtime.event", "params": payload})
            return {"turnId": "turn_9"}
        return {}


@pytest.mark.parametrize("kind", ["cursor", "muse"])
@pytest.mark.parametrize("resume", [False, True])
async def test_cursor_and_muse_bridge_replay(kind, resume):
    client = BridgeReplayClient(kind)
    inp = AdapterInput("ag", "conv", "run", "request", ".", "instructions", None, None, "default-model", [])
    inp.external_session = SimpleNamespace(
        client=client,
        instance=NewInstance(driverKind=kind, displayName=kind),
        native_thread=f"{kind}_thread_1" if resume else None,
        instance_id=f"pi_{kind}",
    )
    inp.history = [{"role": "user", "content": "prior-context"}]
    inp.provider_events = asyncio.Queue()
    inp.mcp_server = SimpleNamespace(token="run-token")
    inp.mcp_url = "http://127.0.0.1/mcp"
    inp.external_message_id = "msg_bridge"
    usage_records = []
    turns = []
    inp.record_usage = usage_records.append
    inp.record_turn = turns.append

    events = [ev async for ev in ExternalProviderAdapter().stream(inp, asyncio.Event())]
    types = [ev["type"] for ev in events]
    assert types[:2] == ["message.start", "provider.session.bound"]
    assert any(ev["type"] == "part.delta" and ev["delta"]["text"] == f"hello from {kind}" for ev in events)
    assert "tool.call" in types and "tool.output.delta" in types and "tool.result" in types
    assert "provider.subagent.updated" in types
    assert "provider.plan.updated" in types
    assert "run.usage" in types
    assert types[-1] == "message.end"
    assert usage_records == [{"tier": "pro"}]
    assert "turn_9" in turns
    assert ("prior-context" in json.dumps(client.calls[-1][1])) == (not resume)


def test_cursor_model_selection_uses_sdk_shape_and_caches_efforts():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required")
    check = """
import assert from 'node:assert/strict';
import { selectedModel } from './scripts/provider-bridge/cursor-worker.mjs';

let calls = 0;
const cursor = {
  async listModels() {
    calls++;
    return { models: [{
      id: 'reasoner', aliases: ['reasoner-alias'],
      parameters: [{ id: 'reasoning_effort', values: [{ value: 'high' }] }],
    }] };
  },
};
assert.equal(await selectedModel(cursor, {}), undefined);
assert.deepEqual(await selectedModel(cursor, { model: 'reasoner' }), { id: 'reasoner' });
assert.equal(calls, 0);
assert.deepEqual(await selectedModel(cursor, { model: 'reasoner-alias', effort: 'high' }), {
  id: 'reasoner-alias', params: [{ id: 'reasoning_effort', value: 'high' }],
});
assert.deepEqual(await selectedModel(cursor, { model: 'reasoner', effort: 'low' }), { id: 'reasoner' });
assert.equal(calls, 1);
process.exit(0);
"""
    subprocess.run([node, "--input-type=module", "-e", check], cwd=REPO_ROOT, check=True, timeout=10)


def test_cursor_rate_limit_classifier():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required")
    check = """
import assert from 'node:assert/strict';
import { isRateLimitError } from './scripts/provider-bridge/cursor-worker.mjs';
assert.equal(isRateLimitError({ name: 'RateLimitError' }), true);
assert.equal(isRateLimitError({ status: 429 }), true);
assert.equal(isRateLimitError({ code: 'PRO_USER_USAGE_LIMIT' }), true);
assert.equal(isRateLimitError({ code: 'INTERNAL_ERROR' }), false);
process.exit(0);
"""
    subprocess.run([node, "--input-type=module", "-e", check], cwd=REPO_ROOT, check=True, timeout=10)


async def test_runtime_requests_handles_user_question_and_generic_tools(tmp_path):
    class FakeMcp:
        allow_shell = True
        tools = {}
        ctx = SimpleNamespace(workspace_path=str(tmp_path))

        async def authorize(self, name, args, step, allow_edits=True):
            if name == "ask_user":
                return ToolResult(ok=True, value={"answers": {"Pick?": {"selectedLabels": ["A"]}}})
            return args

    req = RuntimeRequests(FakeMcp(), {})
    q_res = await req("runtime.userQuestion", {"questions": [{"header": "H", "question": "Pick?", "options": [{"label": "A"}]}]})
    assert q_res == {"answers": {"Pick?": "A"}}
    a_res = await req("runtime.approvalRequest", {"name": "shell", "args": {"command": "echo ok"}})
    assert a_res["behavior"] == "allow"


async def test_pi_ui_request_parses_json_args_and_preserves_mcp_tools(tmp_path):
    from app.adapters.external.pi import PI_MCP_EXTENSION_SOURCE

    assert 'startsWith("mcp__agenthub__")' in PI_MCP_EXTENSION_SOURCE
    assert 'mode === "full"' not in PI_MCP_EXTENSION_SOURCE

    script = r"""
import json, sys
def emit(obj):
    sys.stdout.buffer.write((json.dumps(obj) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()
for raw in sys.stdin:
    req = json.loads(raw)
    if req.get("type") == "get_state":
        emit({"type": "extension_ui_request", "id": "u1", "method": "confirm", "title": "Allow bash?",
              "message": json.dumps({"command": "rm -rf /"})})
        emit({"type": "extension_ui_request", "id": "u2", "method": "confirm", "title": "Allow write?",
              "message": json.dumps({"path": "a.txt", "content": "hi"})})
        emit({"type": "extension_ui_request", "id": "u3", "method": "confirm", "title": "Allow mcp__agenthub__write_artifact?",
              "message": json.dumps({"title": "doc"})})
        emit({"type": "response", "id": req["id"], "success": True, "data": {"sessionId": "s"}})
"""
    client = await PiRpcClient.start([sys.executable, "-c", script], str(REPO_ROOT), {})
    seen = []
    done = asyncio.Event()

    async def handler(method, params):
        seen.append((method, params))
        if len(seen) == 3:
            done.set()
        return {"behavior": "deny"}

    client.handler = handler
    try:
        await client.command("get_state")
        await asyncio.wait_for(done.wait(), timeout=3)
        by_name = {p["name"]: p for _, p in seen}
        assert by_name["Bash"]["args"] == {"command": "rm -rf /"}
        assert by_name["Bash"]["allow_edits"] is False
        assert by_name["Write"]["args"]["file_path"] == "a.txt"
        assert by_name["Write"]["args"]["content"] == "hi"
        assert "mcp__agenthub__write_artifact" in by_name
    finally:
        await client.close()


async def test_opencode_sse_order_nonblocking_approval_and_uri(tmp_path, monkeypatch):
    import socket
    from contextlib import nullcontext
    import uvicorn

    order = []
    app = FastAPI()

    @app.get("/api/global/health")
    async def health():
        return {"healthy": True, "version": "2.1.0"}

    @app.post("/api/session")
    async def create_session():
        return {"id": "oc_1"}

    @app.post("/api/session/oc_1/prompt_async")
    async def prompt_async(request: Request):
        order.append("prompt")
        body = await request.json()
        file_parts = [p for p in body["parts"] if p.get("type") == "file"]
        assert file_parts and file_parts[0]["url"] == "data:image/png;base64,iVBORw0KGgo="
        return JSONResponse({}, status_code=204)

    @app.post("/api/session/oc_1/abort")
    async def abort_session():
        order.append("abort")
        return {"ok": True}

    @app.get("/api/event")
    async def events():
        order.append("sse_connected")

        async def gen():
            yield f"data: {json.dumps({'type': 'permission.asked', 'properties': {'sessionID': 'oc_1', 'id': 'p1', 'permission': 'bash', 'metadata': {'command': 'echo 1'}}})}\n\n"
            await asyncio.sleep(30)

        return StreamingResponse(gen(), media_type="text/event-stream")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_config=None, lifespan="off"))
        server.capture_signals = nullcontext
        srv_task = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            await asyncio.sleep(0.01)
        client = await OpenCodeClient.connect(f"http://127.0.0.1:{port}")
        img = tmp_path / "shot.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n")
        monkeypatch.setattr("app.adapters.multimodal.get_attachment_absolute_path", lambda key: str(img))
        approval_started = asyncio.Event()
        approval_cancelled = asyncio.Event()

        async def blocking_handler(method, params):
            assert params["allow_edits"] is False
            approval_started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                approval_cancelled.set()
                raise
            return {"behavior": "deny"}

        client.handler = blocking_handler
        abort = asyncio.Event()
        inp = AdapterInput(
            "ag", "conv", "run", "hi", str(tmp_path), "sys", None, None, None, [],
            attachments=[SimpleNamespace(id="att", file_name=img.name, kind="image", mime_type="image/png", abs_path=str(img))],
            supports_vision=True,
        )
        inp.external_session = SimpleNamespace(
            client=client, instance=NewInstance(driverKind="opencode", displayName="OC"),
            native_thread=None, instance_id="pi_oc",
        )
        inp.provider_events = asyncio.Queue()
        inp.mcp_server = SimpleNamespace(token="tok")
        inp.mcp_url = "http://127.0.0.1/mcp"
        inp.external_message_id = "msg_oc"

        async def stop_when_blocked():
            await asyncio.wait_for(approval_started.wait(), timeout=3)
            abort.set()

        stopper = asyncio.create_task(stop_when_blocked())
        try:
            _ = [ev async for ev in ExternalProviderAdapter().stream(inp, abort)]
            await stopper
            await asyncio.wait_for(approval_cancelled.wait(), timeout=2)
            assert order[:2] == ["sse_connected", "prompt"]
            assert "abort" in order
        finally:
            await client.close()
            server.should_exit = True
            await srv_task


def test_opencode_default_client_disables_proxy():
    client = OpenCodeClient("http://127.0.0.1:41234")
    assert client.http._trust_env is False


async def test_runtime_requests_respects_allow_edits_flag(tmp_path):
    recorded = []

    class FakeMcp:
        allow_shell = True
        tools = {}
        ctx = SimpleNamespace(workspace_path=str(tmp_path))

        async def authorize(self, name, args, step, allow_edits=True):
            recorded.append((name, allow_edits))
            return args

    req = RuntimeRequests(FakeMcp(), {}, default_allow_edits=False)
    res = await req("runtime.approvalRequest", {"name": "Bash", "args": {"command": "echo hi"}})
    assert res["behavior"] == "allow"
    assert recorded == [("bash", False)]


def test_cursor_and_muse_bridge_helpers(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required")
    img = tmp_path / "pic.png"
    img.write_bytes(b"pngbytes")
    check = f"""
import assert from 'node:assert/strict';
import {{ buildCursorMessage }} from './scripts/provider-bridge/cursor-worker.mjs';
import {{ evaluateMuseAuth, buildMuseTurnPayload }} from './scripts/provider-bridge/muse-worker.mjs';

const curMsg = await buildCursorMessage({{
  prompt: 'hello', instructions: 'be helpful',
  images: [{{ data: Buffer.from('pngbytes').toString('base64'), mimeType: 'image/png' }}],
}});
assert.equal(curMsg.role, 'user');
assert.match(curMsg.content[0].text, /be helpful/);
assert.equal(curMsg.content[1].type, 'image');
assert.equal(curMsg.content[1].data, Buffer.from('pngbytes').toString('base64'));

assert.equal(evaluateMuseAuth(null, [], {{}}), false);
assert.equal(evaluateMuseAuth({{ authenticated: false }}, [{{ id: 'm' }}], {{}}), false);
assert.equal(evaluateMuseAuth(null, [{{ id: 'm' }}], {{}}), true);
assert.equal(evaluateMuseAuth(null, [], {{ MUSE_API_KEY: 'k' }}), true);

const musePayload = await buildMuseTurnPayload({{
  threadId: 's1', prompt: 'hi', instructions: 'sys',
  images: [{{ data: Buffer.from('pngbytes').toString('base64'), mimeType: 'image/png' }}],
}});
assert.match(musePayload.prompt, /sys/);
assert.equal(musePayload.images[0].mimeType, 'image/png');
assert.equal(musePayload.images[0].data, Buffer.from('pngbytes').toString('base64'));
process.exit(0);
"""
    subprocess.run([node, "--input-type=module", "-e", check], cwd=REPO_ROOT, check=True, timeout=10)
