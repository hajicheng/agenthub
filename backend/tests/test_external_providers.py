import asyncio
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.adapters.external.adapter import ExternalProviderAdapter
from app.adapters.external.history import HandoffBudgetError, handoff_budget, history_prompt, select_history
from app.adapters.external.drivers import CodexDriver, codex_policy, launcher, launcher_with_env
from app.adapters.external.rpc import RpcError, StdioClient
from app.adapters.types import AdapterInput
from app.db.bootstrap import DDL, bootstrap_database
from app.services.provider_instances import NewInstance, claude_models, continuation_key, runtime_env
from app.services.provider_mcp import AgentHubLocalMcpServer
from app.services.provider_requests import RuntimeRequests
from app.tools.types import ToolContext
from app.config import REPO_ROOT


@pytest.mark.parametrize("workspace_mode", ["sandbox", "local"])
@pytest.mark.parametrize(("approval_mode", "sandbox"), [("ask", "read-only"), ("auto", "workspace-write"),
                                                       ("full", "workspace-write")])
def test_codex_policy(approval_mode, workspace_mode, sandbox):
    policy = codex_policy(approval_mode, workspace_mode, {"mcp_servers": {}})
    assert policy["sandbox"] == sandbox and policy["approvalPolicy"] == "untrusted"
    assert policy["config"]["mcp_servers"] == {}
    if sys.platform == "win32" and sandbox == "workspace-write":
        assert policy["config"]["windows"] == {"sandbox": "unelevated"}


async def test_codex_unauthenticated_probe_skips_catalogs():
    class Unauthenticated:
        user_agent = "codex/fixture"

        async def call(self, method, params=None):
            assert method == "account/read"
            return {"account": None, "requiresOpenaiAuth": True}

    instance = NewInstance(driverKind="codex", displayName="Fixture", config={"binaryPath": sys.executable})
    result = await CodexDriver().probe(Unauthenticated(), ".", instance)
    assert result["auth"]["authenticated"] is False
    assert result["auth"]["authMethods"] and result["models"] == result["skills"] == []


async def test_codex_probe_effort_levels_follow_advertised_support():
    class Replay:
        user_agent = "codex/fixture"

        async def call(self, method, params=None):
            return {
                "account/read": {"account": {"type": "chatgpt"}},
                "model/list": {"data": [
                    {"id": "explicit", "supportedReasoningEfforts": [{"reasoningEffort": "high"}],
                     "defaultReasoningEffort": "high"},
                    {"id": "gpt-5"},
                    {"id": "gpt-5-chat", "supportedReasoningEfforts": []},
                    {"id": "older-model"},
                ]},
                "skills/list": {},
            }[method]

    instance = NewInstance(driverKind="codex", displayName="Fixture", config={"binaryPath": sys.executable})
    models = (await CodexDriver().probe(Replay(), ".", instance))["models"]
    assert models[0]["effortLevels"] == ["high"]
    assert models[0]["defaultReasoningEffort"] == "high"
    assert models[1]["effortLevels"] == ["low", "medium", "high", "xhigh"]
    assert all("effortLevels" not in model for model in models[2:])


def test_claude_approval_gate_deduplicates_hooks_and_callback():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for the approval gate")
    check = """
import assert from 'node:assert/strict';
import { createApprovalGate } from './scripts/provider-bridge/approvals.mjs';
let count = 0;
const approve = createApprovalGate(async () => ({ approval: ++count }));
assert.deepEqual(await Promise.all([approve('tool-1', 'Bash', {}), approve('tool-1', 'Bash', {})]),
                 [{ approval: 1 }, { approval: 1 }]);
assert.deepEqual(await approve('tool-2', 'Bash', {}), { approval: 2 });
"""
    subprocess.run([node, "--input-type=module", "-e", check], cwd=REPO_ROOT, check=True, timeout=10)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shim fixture")
def test_windows_launcher_resolves_executable_without_using_shell(tmp_path):
    target = tmp_path / "bin" / "claude.exe"
    target.parent.mkdir()
    target.touch()
    shim = tmp_path / "claude.cmd"
    shim.write_text(r'"%dp0%\bin\claude.exe" %*')
    assert launcher(str(shim)) == [str(target)]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shim fixture")
def test_workbuddy_managed_cli_launches_with_node(tmp_path, monkeypatch):
    from app.services.provider_instances import find_local_binary

    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path))
    modules = tmp_path / "tools/workbuddy/node_modules"
    target = modules / "@tencent-ai/codebuddy-code/bin/codebuddy"
    target.parent.mkdir(parents=True)
    target.touch()
    shim = modules / ".bin/codebuddy.cmd"
    shim.parent.mkdir()
    shim.write_text(r'node "%~dp0\..\@tencent-ai\codebuddy-code\bin\codebuddy" %*')
    node = shim.parent / "node.exe"
    node.touch()
    assert Path(find_local_binary("workbuddy", "codebuddy")) == shim
    assert launcher(str(shim)) == [str(node), str(target)]


async def test_rpc_timeout_identifies_method():
    import os

    client = await StdioClient.start([sys.executable, "-c", "import sys; sys.stdin.read()"],
                                     str(REPO_ROOT), dict(os.environ))
    try:
        with pytest.raises(TimeoutError, match="turn.start"):
            await client.call("turn.start", timeout=0.05)
    finally:
        await client.close()


async def test_rpc_retains_bounded_redacted_stderr():
    import os

    script = """import sys
sys.stdin.readline()
for i in range(35):
    print(f'line:{i} credential-fixture', file=sys.stderr, flush=True)
"""
    client = await StdioClient.start([sys.executable, "-c", script], str(REPO_ROOT),
                                     {**os.environ, "TEST_API_KEY": "credential-fixture"})
    try:
        with pytest.raises(RpcError):
            await client.call("test")
        await client.stderr_reader
        diagnostic = client.diagnostic("startup failed", include_stderr=True)
        assert len(client.stderr) == 30 and "line:34 [redacted]" in diagnostic
        assert "line:0 " not in diagnostic and "credential-fixture" not in diagnostic
    finally:
        await client.close()


class ReplayClient:
    def __init__(self, kind):
        self.kind = kind
        self.notifications = asyncio.Queue()
        self.calls = []
        self.handle = json.loads((Path(__file__).parent / "fixtures/external" / (kind + "-thread.json")).read_text())

    async def call(self, method, params, **kwargs):
        self.calls.append((method, params))
        if method == "turn.interrupt":
            return {}
        if method == self.handle["method"]:
            return self.handle["result"]
        if method in ("thread/resume", "thread.resume"):
            assert params["threadId"] == "thread-fixture"
            return self.handle["result"]
        if method == "thread/inject_items":
            raise RpcError("unsupported", -32601)
        if method == "turn/start":
            for m, p in [
                ("item/agentMessage/delta", {"itemId": "i", "delta": "hello"}),
                ("turn/completed", {"turn": {"id": "t", "status": "completed"}})
            ]:
                self.notifications.put_nowait({"method": m, "params": p})
            return {"turn": {"id": "t"}}
        assert method == "turn.start"
        for p in [
            {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0, "delta": {"text": "hello"}}},
            {"type": "result", "subtype": "success", "usage": {}}
        ]:
            self.notifications.put_nowait({"method": "runtime.event", "params": p})
        return {}


def test_provider_schema_upgrades_existing_agents():
    with sqlite3.connect(":memory:") as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute(DDL[0])
        db.execute("""INSERT INTO agents(id,name,avatar,description,capabilities,system_prompt,adapter_name,
                    tool_names,created_at) VALUES('old','Old','x','Existing','[]','test','codex','[]',1)""")
        bootstrap_database(db)
        bootstrap_database(db)
        assert db.execute("SELECT provider_instance_id,provider_options_json FROM agents WHERE id='old'").fetchone() == (
            None, "{}")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("kind", ["codex", "claude-code-cli"])
@pytest.mark.parametrize("resume", [False, True])
async def test_driver_replay(kind, resume):
    client = ReplayClient(kind)
    inp = AdapterInput("ag", "conv", "run", "request", ".", "instructions", None, None, None, [])
    inp.external_session = SimpleNamespace(client=client, instance=NewInstance(driverKind=kind, displayName=kind),
        native_thread="thread-fixture" if resume else None, instance_id="pi")
    inp.history = [{"role": "user", "content": "handoff-history"}]
    inp.provider_events = asyncio.Queue()
    inp.mcp_server = SimpleNamespace(token="run-token")
    inp.mcp_url = "http://127.0.0.1/mcp"
    inp.external_message_id = "msg"
    events = [ev async for ev in ExternalProviderAdapter().stream(inp, asyncio.Event())]
    assert [ev["type"] for ev in events][:2] == ["message.start", "provider.session.bound"]
    assert next(ev for ev in events if ev["type"] == "part.delta")["delta"]["text"] == "hello"
    assert events[-1]["type"] == "message.end"
    assert ("handoff-history" in json.dumps(client.calls[-1][1])) == (not resume)


async def test_shared_history_cursor_and_legacy_thread():
    inp = AdapterInput("ag", "conv", "run", "request", ".", "instructions", None, None, None, [])
    inp.external_session = SimpleNamespace(history_state={})
    inp.history = [
        {"role": "user", "content": "first question"},
        {"role": "user", "content": "[DeepSeek]: previous answer", "peerMessageId": "p1"},
        {"role": "user", "content": "already asked"},
        {"role": "assistant", "content": "own answer"},
        {"role": "user", "content": "next question"},
        {"role": "user", "content": "[Claude]: next answer", "peerMessageId": "p2"},
    ]
    legacy = await history_prompt(inp, True)
    assert "previous answer" in legacy and "next answer" in legacy
    assert "own answer" not in legacy and "already asked" not in legacy
    assert inp.external_session.inline_history["cursor"] == "p2"
    inp.external_session = SimpleNamespace(history_state={"cursor":"p1"})
    delta = await history_prompt(inp, True)
    assert "previous answer" not in delta and "first question" not in delta
    assert "next question" in delta and "next answer" in delta and "peerMessageId" not in delta
    inp.external_session = SimpleNamespace(history_state={"cursor":"p2"})
    assert await history_prompt(inp, True) == "request"
    assert "previous answer" in (await history_prompt(inp, False))


def test_long_peer_reply_is_recoverable_and_never_split():
    history = [
        {"role": "user", "messageId": "q", "content": "question"},
        {"role": "user", "peerMessageId": "p1", "content": "[Peer]: " + "文" * 30000},
        {"role": "user", "peerMessageId": "p2", "content": "[Peer]: short"},
    ]
    plan = select_history(history, "conv", 64000)
    assert plan.cost() <= 64000 and plan.selected == ["q", "p2"] and plan.omitted == ["p1"]
    assert "文" not in plan.inline() and "read_agent_output" in plan.inline()
    assert "Omitted IDs: p1" in plan.inline() and "nextTextOffset" in plan.inline()


def test_handoff_dynamic_budget(monkeypatch):
    inp = AdapterInput("ag", "conv", "run", "request", ".", "instructions", None, None, None, [])
    monkeypatch.delenv("T3CODE_CONTEXT_HANDOFF_TOKEN_CAP", raising=False)
    assert handoff_budget(inp, {}, False) == 64000
    state = {"window": 100000, "threshold": 80000, "used": 50000}
    assert handoff_budget(inp, state, True) == 13991
    inp.attachments = [SimpleNamespace(kind="image"), SimpleNamespace(kind="file")]
    assert handoff_budget(inp, state, True) == 1703
    monkeypatch.setenv("T3CODE_CONTEXT_HANDOFF_TOKEN_CAP", "2048")
    assert handoff_budget(inp, {}, False) == 8192
    with pytest.raises(HandoffBudgetError):
        select_history([{"role":"user", "content":"x", "messageId":"msg"}], "conv", 200)


@pytest.mark.parametrize("error", [None, -32601, -32602])
async def test_codex_native_handoff_and_fallback(error):
    inp = AdapterInput("ag", "conv", "run", "request", ".", "instructions", None, None, None, [])
    saved = []

    async def call(method, params):
        assert method == "thread/inject_items" and params["threadId"] == "native"
        assert [item["role"] for item in params["items"]] == ["user", "user", "assistant"]
        assert "peer answer" in params["items"][-1]["content"][0]["text"]
        if error:
            raise RpcError("fixture", error)

    inp.external_session = SimpleNamespace(client=SimpleNamespace(call=call), native_thread="native",
        history_state={}, save_history=lambda state: saved.append(state.copy()))
    inp.history = [{"role":"user", "messageId":"m1", "content":"question"},
                   {"role":"user", "peerMessageId":"m2", "content":"peer answer"}]
    if error == -32602:
        with pytest.raises(RpcError):
            await history_prompt(inp, True, codex=True)
        assert saved[-1]["status"] == "pending"
        return
    prompt = await history_prompt(inp, True, codex=True)
    assert saved[0]["status"] == "pending"
    if error:
        assert "peer answer" in prompt and prompt.endswith("request")
    else:
        assert prompt == "request" and saved[-1]["status"] == "injected"
        assert await history_prompt(inp, True, codex=True) == "request"


async def test_claude_authentication_failure_is_actionable():
    client = ReplayClient("claude-code-cli")
    client.diagnostic = lambda message, **kwargs: message
    for frame in [{"type": "assistant", "error": "authentication_failed", "message": {"content": []}},
                  {"type": "result", "subtype": "success", "is_error": True}]:
        client.notifications.put_nowait({"method": "runtime.event", "params": frame})
    inp = AdapterInput("ag", "conv", "run", "request", ".", "instructions", None, None, None, [])
    inp.external_session = SimpleNamespace(client=client, instance=NewInstance(
        driverKind="claude-code-cli", displayName="Claude"), native_thread=None, instance_id="pi")
    inp.provider_events = asyncio.Queue()
    inp.external_message_id = "msg"
    inp.mcp_server = SimpleNamespace(token="run-token")
    inp.mcp_url = "http://127.0.0.1/mcp"
    with pytest.raises(RpcError, match="Claude Code 认证失败"):
        async for _ in ExternalProviderAdapter().stream(inp, asyncio.Event()):
            pass


async def test_mcp_transport_and_run_scope():
    ctx = ToolContext("conv", ".", "agent", "run", asyncio.Event())
    server = AgentHubLocalMcpServer(ctx, None, lambda *args, **kwargs: None)
    async with server.listen() as url, httpx.AsyncClient(trust_env=False) as client:
        frame = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        assert (await client.post(url, json=frame)).status_code == 403
        headers = {"Authorization": "Bearer " + server.token}
        result = await client.post(url, json=frame, headers=headers)
        tools = {tool["name"] for tool in result.json()["result"]["tools"]}
        assert tools == {"read_attachment", "list_agent_runs", "read_agent_output", "wait_agent_run", "send_to_agent",
                         "write_artifact", "read_artifact", "ask_user", "deploy_artifact", "deploy_workspace"}
        scoped = AgentHubLocalMcpServer(ctx, None, lambda *args: None, has_output_schema=True)
        assert "submit_output" in scoped.tools
        frame.update(method="tools/call", params={"name": "bash", "arguments": {}})
        assert "error" in (await client.post(url, json=frame, headers=headers)).json()
        assert "data:" in (await client.post(url, json=frame, headers={**headers, "accept": "text/event-stream"})).text


async def test_mcp_stdio_shim():
    from app.config import REPO_ROOT
    import os
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for the stdio shim")
    server = AgentHubLocalMcpServer(ToolContext("conv", ".", "agent", "run", asyncio.Event()),
                                   None, lambda *args, **kwargs: None)
    async with server.listen() as url:
        process = await asyncio.create_subprocess_exec(
            node, str(REPO_ROOT / "scripts/provider-bridge/mcp-stdio.mjs"),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            env={**os.environ, "AGENTHUB_MCP_URL": url, "AGENTHUB_MCP_TOKEN": server.token})
        code = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode() + b"\n"
        output, _ = await asyncio.wait_for(process.communicate(code), 8)
        assert process.returncode == 0
        assert "read_artifact" in {tool["name"] for tool in json.loads(output)["result"]["tools"]}


async def test_runtime_requests_preserve_vendor_approval_and_answer_shape(tmp_path):
    from app.tools.types import ToolResult

    async def authorize(name, args, step, *, allow_edits=True):
        if name == "ask_user":
            return ToolResult(True, {"answers": {"Continue?": {"selectedLabels": ["Yes"]}}})
        if name == "fs_edit":
            assert not allow_edits
            return {**args, "path": str(tmp_path / "a.txt")}
        return ToolResult(False, error="Rejected")

    mcp = SimpleNamespace(authorize=authorize, ctx=SimpleNamespace(workspace_path=str(tmp_path)))
    requests = RuntimeRequests(mcp, {"change": [{"path": "a.txt", "diff": "+one"}]})
    assert await requests("item/fileChange/requestApproval", {"itemId": "change"}) == {"decision": "accept"}
    requests.file_changes["escape"] = [{"path": "../outside.txt", "diff": "+one"}]
    assert await requests("item/fileChange/requestApproval", {"itemId": "escape"}) == {"decision": "decline"}
    assert await requests("item/commandExecution/requestApproval", {"command": "ls"}) == {"decision": "decline"}
    assert await requests("item/tool/requestUserInput", {"questions": [
        {"id": "confirm", "question": "Continue?", "options": [{"label": "Yes"}, {"label": "No"}]}]}) == {
            "answers": {"confirm": {"answers": ["Yes"]}}}


async def test_codex_probe_paginates_model_list():
    class Paginated:
        user_agent = "codex/fixture"

        async def call(self, method, params=None):
            if method == "account/read":
                return {"account": {"type": "chatgpt"}}
            if method == "model/list":
                if params and params.get("cursor") == "page-2":
                    return {"data": [{"id": "id-2", "model": "gpt-6.2-sol", "displayName": "GPT-6.2 Sol"}]}
                return {"data": [{"id": "id-1", "model": "gpt-5.4", "displayName": "GPT-5.4"}], "nextCursor": "page-2"}
            return {}

    instance = NewInstance(driverKind="codex", displayName="Fixture", config={"binaryPath": sys.executable})
    models = (await CodexDriver().probe(Paginated(), ".", instance))["models"]
    assert [m["id"] for m in models] == ["gpt-5.4", "gpt-6.2-sol"]


def test_claude_switch_and_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path / "data"))
    settings = tmp_path / "settings.json"
    instance = NewInstance(driverKind="claude-code-cli", displayName="Claude", config={"homePath": str(tmp_path)})
    values = {"ANTHROPIC_AUTH_TOKEN": "fixture-token", "ANTHROPIC_BASE_URL": "https://example.test/anthropic",
              "ANTHROPIC_MODEL": "pro[1m]", "ANTHROPIC_DEFAULT_OPUS_MODEL": "pro[1m]",
              "ANTHROPIC_DEFAULT_HAIKU_MODEL": "flash", "NODE_OPTIONS": "ignored"}
    settings.write_text(json.dumps({"env": values}), encoding="utf-8-sig")
    env = runtime_env("pi_test", instance)
    assert env["ANTHROPIC_AUTH_TOKEN"] == "fixture-token" and "NODE_OPTIONS" not in env
    assert claude_models(env) == [{"id": "pro[1m]", "name": "pro[1m]", "isDefault": True},
                                  {"id": "flash", "name": "flash", "isDefault": False}]
    assert "fixture-token" not in instance.model_dump_json()
    settings.write_text(json.dumps({"env": {"ANTHROPIC_AUTH_TOKEN": "new-token", "ANTHROPIC_MODEL": "other"}}))
    updated = runtime_env("pi_test", instance)
    assert updated["ANTHROPIC_AUTH_TOKEN"] == "new-token" and "ANTHROPIC_BASE_URL" not in updated
    assert [m["id"] for m in claude_models(updated)] == ["other"]
    instance.config.apiBaseUrl = "https://override.test"
    assert "ANTHROPIC_AUTH_TOKEN" not in runtime_env("pi_test", instance)
    instance.config.apiBaseUrl = None
    instance.apiKey = "explicit"
    assert "ANTHROPIC_AUTH_TOKEN" not in runtime_env("pi_test", instance)
    instance.apiKey = None
    instance.config.homeMode = "isolated"
    assert "ANTHROPIC_MODEL" not in runtime_env("pi_test", instance)


def test_codex_default_inherit_user_copies_only_auth_json(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path / "data"))
    fake_codex_home = tmp_path / "user-codex"
    fake_codex_home.mkdir()
    (fake_codex_home / "auth.json").write_text('{"auth_mode":"chatgpt"}', encoding="utf-8")
    (fake_codex_home / "config.toml").write_text('model_provider = "cc-switch"', encoding="utf-8")

    instance = NewInstance(driverKind="codex", displayName="Codex", config={"homePath": str(fake_codex_home)})
    assert instance.config.homeMode == "inherit_user"
    env = runtime_env("pi_shadow", instance)
    shadow = Path(env["CODEX_HOME"])
    assert shadow.name == "shadow" and shadow.is_relative_to(tmp_path / "data")
    assert (shadow / "auth.json").read_text(encoding="utf-8") == '{"auth_mode":"chatgpt"}'
    assert not (shadow / "config.toml").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shim fixture")
def test_windows_electron_cmd_shim_preserves_env_flags_and_asar_entry(tmp_path):
    app_root = tmp_path / "DeepSeek Harness"
    exe = app_root / "DeepSeek Harness.exe"
    asar = app_root / "resources" / "app.asar"
    shim = app_root / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd"
    exe.parent.mkdir(parents=True)
    asar.parent.mkdir(parents=True)
    shim.parent.mkdir(parents=True)
    exe.touch()
    asar.touch()
    shim.write_text(
        '@echo off\nset "ELECTRON_RUN_AS_NODE=1"\n'
        '"%~dp0..\\..\\..\\..\\DeepSeek Harness.exe" --expose-internals '
        '"%~dp0..\\..\\..\\app.asar\\dsh\\node_modules\\@deepseek-ai\\dsh-desktop-host\\lib\\cli.js" %*\n',
        encoding="utf-8",
    )
    argv, env = launcher_with_env(str(shim))
    assert argv[0] == str(exe.resolve())
    assert argv[1] == "--expose-internals"
    assert argv[2].endswith("cli.js")
    assert env == {"ELECTRON_RUN_AS_NODE": "1"}


def test_detect_local_drivers_filters_to_installed_binaries(tmp_path, monkeypatch):
    from app.services.provider_instances import detect_local_drivers

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty-local"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "empty-pf"))
    installed = {"codex": "/usr/local/bin/codex", "claude": "/usr/local/bin/claude"}
    monkeypatch.setattr(shutil, "which", lambda name: installed.get(name))
    detected = detect_local_drivers()
    assert detected == [
        {"driverKind": "codex", "displayName": "Codex", "binaryPath": "/usr/local/bin/codex"},
        {"driverKind": "claude-code-cli", "displayName": "Claude Code", "binaryPath": "/usr/local/bin/claude"},
    ]

    if sys.platform == "win32":
        dsh_cmd = tmp_path / "empty-local" / "Programs" / "DeepSeek Harness" / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd"
        dsh_cmd.parent.mkdir(parents=True)
        dsh_cmd.touch()
        detected_with_dsh = detect_local_drivers()
        assert any(item["driverKind"] == "deepseek-harness" and item["binaryPath"] == str(dsh_cmd) for item in detected_with_dsh)


def test_provider_identity_and_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UNRELATED_API_KEY", "never-forward")
    instance = NewInstance(driverKind="codex", displayName="Codex", apiKey="instance-key")
    env = runtime_env("pi_test", instance)
    assert env["OPENAI_API_KEY"] == "instance-key" and "UNRELATED_API_KEY" not in env
    assert Path(env["CODEX_HOME"]).name == "isolated" and Path(env["CODEX_HOME"]).is_relative_to(tmp_path)
    assert continuation_key(instance, ".", {}) != continuation_key(instance.model_copy(update={"apiKey": "new"}), ".", {})


async def test_slash_command_defers_inline_context():
    inp = AdapterInput("ag", "conv", "run", "/compact", ".", "instructions", None, None, None, [])
    inp.external_session = SimpleNamespace(history_state={})
    inp.history = [{"role": "user", "content": "earlier", "messageId": "q1"},
                   {"role": "assistant", "content": "prior reply", "messageId": "a1"}]
    assert await history_prompt(inp, False) == "/compact"
    inp.prompt = "continue"
    assert "prior reply" in await history_prompt(inp, True)


def test_history_prioritizes_intact_messages_and_lists_only_recent_omissions():
    history = [{"role": "user", "messageId": "first", "content": "start"}]
    history.extend({"role": "assistant", "messageId": f"old{i}", "content": "文" * 2000} for i in range(40))
    history.extend([{"role": "user", "messageId": "last-q", "content": "end"},
                    {"role": "assistant", "messageId": "last-a", "content": "reply"}])
    plan = select_history(history, "conv", 4096)
    assert plan.selected == ["first", "last-q", "last-a"]
    assert len(plan.omitted) == 40 and plan.cost() <= 4096
    assert "old19" not in plan.inline() and "old20" in plan.inline() and "old39" in plan.inline()
