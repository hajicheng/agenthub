from __future__ import annotations

import hashlib
import io
import json
import platform
import tarfile
import zipfile
from types import SimpleNamespace

import pytest

from app.adapters.external.acp import AcpDriver, AcpSessionRuntime
from app.adapters.external.acp_stream import Projection, antigravity_children
from app.adapters.external.rpc import RpcError
from app.services.acp_registry import AcpRegistryManager, extract_archive
from app.services.acp_forms import answer_form
from app.services.provider_instances import NewInstance


@pytest.mark.parametrize("kind", ["deepseek-harness", "workbuddy"])
async def test_acp_probe_effort_and_declared_config_forwarding(kind):
    state = {
        "sessionId": "thread",
        "models": {"availableModels": [{"modelId": "current"}]},
        "configOptions": [
            {"id": "thinking", "category": "reasoning", "select": {"options": [{"value": "low"}, {"value": "high"}]}},
            {"id": "style", "options": [{"options": [{"value": "precise"}]}]},
            {"id": "unchanged", "currentValue": "same"},
        ],
    }
    calls = []

    class Replay:
        info = {}
        capabilities = {}
        profile = None
        binary_path = "fake-acp"

        async def call(self, method, params, **kwargs):
            if method == "session/new":
                return state
            calls.append((method, params))
            return {}

        def drain_notifications(self):
            return []

    instance = NewInstance(driverKind=kind, displayName="Replay")
    client = Replay()
    snapshot = await AcpDriver(kind).probe(client, ".", instance)
    assert snapshot["models"][0]["effortLevels"] == ["low", "high"]
    runtime = AcpSessionRuntime(client, instance, ".")
    await runtime.open(None)
    await runtime.configure(state, {
        "reasoningEffort": "high",
        "acpConfig": {"style": "precise", "unknown": "ignore", "unchanged": "same", "thinking": "low"},
    }, None)
    assert calls == [
        ("session/set_config_option", {"sessionId": "thread", "configId": "thinking", "value": "high"}),
        ("session/set_config_option", {"sessionId": "thread", "configId": "style", "value": "precise"}),
    ]


def make_zip(name, data=b"fixture"):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr(name, data)
    return output.getvalue()


def test_sha256_and_archive_isolation(tmp_path):
    data = make_zip("nested/agent")
    with pytest.raises(ValueError, match="checksum"):
        extract_archive(data, "0" * 64, tmp_path)
    assert not (tmp_path / "nested").exists()
    extract_archive(data, hashlib.sha256(data).hexdigest(), tmp_path)
    assert (tmp_path / "nested" / "agent").read_bytes() == b"fixture"


@pytest.mark.parametrize("name", ["../outside", "/absolute", "C:/drive", r"nested\..\escape", "CON.txt", "path:stream"])
def test_archive_rejects_escape_and_special_paths(tmp_path, name):
    data = make_zip(name)
    with pytest.raises(ValueError, match="Unsafe"):
        extract_archive(data, hashlib.sha256(data).hexdigest(), tmp_path)


def test_tar_links_are_rejected(tmp_path):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        member = tarfile.TarInfo("link")
        member.type = tarfile.SYMTYPE
        member.linkname = "../outside"
        archive.addfile(member)
    data = output.getvalue()
    with pytest.raises(ValueError, match="regular files"):
        extract_archive(data, hashlib.sha256(data).hexdigest(), tmp_path)


def test_antigravity_projects_native_child_launches():
    assert antigravity_children("invoke_subagent", {"Role": "Reviewer", "Prompt": "Check the changes"}) == [
        ("Reviewer", "Check the changes")]
    assert len(antigravity_children("swarm", {"action": "add", "n": 1000000})) == 64


@pytest.mark.parametrize(("vendor", "suffix", "expected"), [
    ("droid-acp", "_other", {"q1": "other", "q1_other": "custom"}),
    ("omp-acp", "__other", {"q1__other": "custom"}),
    ("opencode-acp", "_custom", {"q1_custom": "custom"}),
])
async def test_registry_elicitation_companion(vendor, suffix, expected):
    async def ask(questions):
        assert len(questions) == 1
        return {questions[0]["question"]: "custom"}

    reply = await answer_form(vendor, {"requestedSchema": {"properties": {
        "q1": {"title": "Question", "type": "string", "oneOf": [{"const": "a", "title": "A"}]},
        "q1" + suffix: {"type": "string"}}}}, ask)
    assert reply == {"action": "accept", "content": expected}


async def test_acp_terminal_scope_and_output(tmp_path, monkeypatch):
    import asyncio
    import sys
    from app.services import acp_callbacks
    from app.tools.command_scope import command_scopes
    from app.tools.types import ToolContext

    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(acp_callbacks, "get_workspace_for_conversation",
                        lambda _: {"mode": "local", "boundPath": str(tmp_path), "rootPath": str(tmp_path)})
    approvals = []

    async def authorize(name, args, step, **kwargs):
        approvals.append(name)
        return args

    ctx = ToolContext("conv", str(tmp_path), "agent", "acp-test", asyncio.Event())
    callbacks = acp_callbacks.AcpCallbacks(SimpleNamespace(ctx=ctx, authorize=authorize))
    callbacks.session_id = "session"
    client = SimpleNamespace(handler=None)
    async with callbacks.bind(client):
        with pytest.raises(ValueError):
            await callbacks("terminal/create", {"sessionId": "wrong", "command": sys.executable})
        result = await callbacks("terminal/create", {"sessionId": "session", "command": sys.executable,
            "args": ["-c", "print('ACP terminal test')"], "outputByteLimit": 12})
        req = result
        with pytest.raises(ValueError):
            await callbacks("terminal/output", {**req, "sessionId": "wrong"})
        with pytest.raises(ValueError):
            await callbacks("terminal/output", {"terminalId": "unowned"})
        assert await callbacks("terminal/wait_for_exit", req) == {"exitCode": 0}
        output = await callbacks("terminal/output", req)
        assert output["truncated"] and "test" in output["output"]
        await callbacks("terminal/release", req)
    command_scopes.release(ctx.run_id)
    assert approvals == ["bash"] and client.handler is None and not callbacks.terminals


async def test_acp_permission_requires_structured_agenthub_identity():
    from app.services.acp_callbacks import AcpCallbacks

    callbacks = AcpCallbacks(SimpleNamespace(tools={"read_artifact": object()}))
    opts = [{"kind": "allow_once", "optionId": "allow"}, {"kind": "reject_once", "optionId": "reject"}]
    for title in ("mcp__agenthub__read_artifact", "MCP Tool read_artifact", "Run mcp_agenthub_read_artifact"):
        call = {"title": title, "kind": "other"}
        reply = await callbacks.permission({}, {"toolCall": call, "options": opts})
        assert reply["outcome"]["optionId"] == "reject"
    call = {"name": "read_artifact", "_meta": {"mcp": {"serverName": "agenthub", "toolName": "read_artifact"}}}
    assert (await callbacks.permission({}, {"toolCall": call, "options": opts}))["outcome"]["optionId"] == "allow"
    call = {"name": "mcp__agenthub__read_artifact", "_meta": {"mcp": {"serverName": "different"}}}
    assert (await callbacks.permission({}, {"toolCall": call, "options": opts}))["outcome"]["optionId"] == "reject"


async def test_antigravity_usage_uses_scoped_copy_of_acp_profile(tmp_path, monkeypatch):
    import asyncio
    from pathlib import Path
    from app.services import antigravity_installation
    from app.services.provider_instances import ProviderConfig, runtime_env

    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    instance = NewInstance(driverKind="antigravity", displayName="Fixture", config=ProviderConfig(homeMode="isolated"))
    env = runtime_env("agy-test", instance)
    source = Path(env["GEMINI_HOME"]) / "antigravity-acp" / "antigravity-oauth-token"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"fixture-profile-token")
    reader = asyncio.get_running_loop().create_future()
    reader.set_result(json.dumps({"status": "SUCCESS", "command": {"data": {
        "groups": [{"name": "Fixture", "buckets": [{"id": "test", "remaining_fraction": 0.75}]}]}}}).encode())
    work_dir = None

    async def close():
        pass

    async def start(argv, cwd, usage_env):
        nonlocal work_dir
        work_dir = Path(cwd)
        assert argv == ["agy", "usage", "--json"]
        assert usage_env["HOME"] == cwd and usage_env["AGY_ACP_FORCE_FILE_STORAGE"] == "1"
        assert "GEMINI_HOME" not in usage_env
        token = work_dir / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        assert token.read_bytes() == b"fixture-profile-token"
        return SimpleNamespace(reader=reader, close=close)

    monkeypatch.setattr(antigravity_installation.UsageProcess, "start", start)
    result = await antigravity_installation.usage(["agy"], str(tmp_path), env)
    assert result["windows"][0]["usedPercent"] == 25
    assert source.exists() and not work_dir.exists()


async def test_acp_sessionless_elicitation_requires_a_live_session(monkeypatch):
    import asyncio
    from app.services import acp_callbacks

    callbacks = acp_callbacks.AcpCallbacks(SimpleNamespace(ctx=SimpleNamespace(
        abort_event=asyncio.Event(), conversation_id="conversation")))
    monkeypatch.setattr(acp_callbacks, "get_workspace_for_conversation", lambda _: {"mode": "local"})

    async def elicit(_):
        return {"action": "decline"}

    monkeypatch.setattr(callbacks, "elicitation", elicit)
    with pytest.raises(ValueError):
        await callbacks("elicitation/create", {})
    callbacks.session_id = "native"
    assert await callbacks("elicitation/create", {}) == {"action": "decline"}
    with pytest.raises(ValueError):
        await callbacks("elicitation/create", {"sessionId": "wrong"})


@pytest.mark.parametrize(("kind", "package", "launcher"), [("npx", "@test/example@1.2.3", "npx"),
                                                            ("uvx", "example==1.2.3", "uvx")])
async def test_registry_pins_package_and_uninstalls(tmp_path, monkeypatch, kind, package, launcher):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    registry = AcpRegistryManager()
    entry = {"id": "fixture", "version": "4.5.6", "distribution": {kind: {"package": package}}}
    registry.cache = (float("inf"), [entry])
    first = await registry.prepare("fixture", None, None)
    assert await registry.prepare("fixture", "4.5.6", None) == first
    command, env = registry.command("fixture", "4.5.6")
    assert command[0] == launcher and "1.2.3" in " ".join(command)
    assert next(iter(env.values())).startswith(str(tmp_path))
    await registry.uninstall("fixture", "4.5.6")
    with pytest.raises(FileNotFoundError):
        registry.command("fixture", "4.5.6")
    entry["distribution"][kind]["package"] = "example@latest"
    with pytest.raises(ValueError, match="exact version"):
        await registry.prepare("fixture", None, None)


async def test_registry_binary_install(tmp_path, monkeypatch):
    from app.services import acp_registry as module

    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    data = make_zip("bin/agent")
    machine = platform.machine().lower()
    host = platform.system().lower() + "-" + {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    entry = {"id": "fixture", "version": "1.0.0", "distribution": {"binary": {host: {
        "archive": "https://example.test/package.zip", "cmd": "./bin/agent", "sha256": hashlib.sha256(data).hexdigest()}}}}

    async def download(url, limit, *, timeout=module.INDEX_TIMEOUT):
        assert timeout == (module.INDEX_TIMEOUT if url == module.REGISTRY_URL else module.ARCHIVE_TIMEOUT)
        return json.dumps({"agents": [entry]}).encode() if url == module.REGISTRY_URL else data

    monkeypatch.setattr(module, "download", download)
    registry = AcpRegistryManager()
    await registry.prepare("fixture", None, None)
    command, _ = registry.command("fixture", "1.0.0")
    assert command[0].endswith("agent")


async def test_registry_archive_download_does_not_block_search_or_other_uninstall(tmp_path, monkeypatch):
    import asyncio
    from app.services import acp_registry as module

    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    registry = AcpRegistryManager()
    started, release = asyncio.Event(), asyncio.Event()
    data = make_zip("agent")
    machine = platform.machine().lower()
    host = platform.system().lower() + "-" + {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    package = {"id": "package", "version": "1.0.0", "distribution": {"npx": {"package": "fixture@1.0.0"}}}
    binary = {"id": "binary", "version": "1.0.0", "distribution": {"binary": {host: {
        "archive": "https://example.test/archive.zip", "cmd": "agent", "sha256": hashlib.sha256(data).hexdigest()}}}}

    async def download(url, limit, **kwargs):
        started.set()
        await release.wait()
        return data

    registry.cache = (float("inf"), [package, binary])
    await registry.prepare("package", None, None)
    monkeypatch.setattr(module, "download", download)
    install = asyncio.create_task(registry.prepare("binary", None, None))
    try:
        await asyncio.wait_for(started.wait(), 2)
        assert await asyncio.wait_for(registry.agents(), 2) == [package, binary]
        await asyncio.wait_for(registry.uninstall("package", "1.0.0"), 2)
    finally:
        release.set()
        await asyncio.wait_for(install, 2)


class Replay:
    def __init__(self, capabilities):
        self.capabilities = capabilities
        self.calls = []
        self.notifications = []

    def drain_notifications(self):
        frames, self.notifications = self.notifications, []
        self.calls.append(("drain", {}))
        return frames

    async def call(self, method, params, **kwargs):
        self.calls.append((method, params))
        if method == "session/load":
            self.notifications.append({"method": "session/update"})
            raise RpcError("unknown session", -32602)
        return {"sessionId": "fixture", "success": True, "queued": True}


@pytest.mark.parametrize("kind", ["fx", "kiro"])
async def test_acp_extensions_and_resume_fallback(kind):
    client = Replay({"loadSession": True, "sessionCapabilities": {"fork": {"_meta": {"kiro": {"messageId": True}}}},
                     "_meta": {"fx": {"steering": True}, "kiro": {"extensionMethods": ["_kiro/session/compact"]}}})
    runtime = AcpSessionRuntime(client, NewInstance(driverKind=kind, displayName=kind), ".")
    thread, resumed, _ = await runtime.open("missing")
    assert not resumed and thread == "fixture"
    assert not client.notifications and [m for m, _ in client.calls][:3] == ["session/load", "drain", "session/new"]
    await runtime.steer("more")
    method, params = client.calls[-1]
    if kind == "kiro":
        assert method == "_session/steer" and params["message"] == "more"
        await runtime.control("compact", thread, None)
        await runtime.control("fork", thread, "previous-prompt")
        assert client.calls[-1][1]["_meta"]["kiro"]["messageId"] == "previous-prompt"
    else:
        assert method == "session/prompt" and params["_meta"]["fx"]["steer"]
        projection = Projection(runtime, SimpleNamespace(record_turn=None))
        projected = list(projection.events({"sessionUpdate": "tool_call", "toolCallId": "child",
            "title": "subagent", "status": "completed", "rawInput": {"request": {"action": "run", "task": "inspect"}}}))
        assert ("provider.subagent.updated", {"subagentId": "child", "title": "inspect",
                   "status": "completed", "summary": None}) in projected


def test_deepseek_harness_acp_driver_and_env(tmp_path, monkeypatch):
    from app.adapters.external.acp import AcpDriver
    from app.adapters.external.adapter import ExternalProviderAdapter
    from app.adapters.external.drivers import DRIVERS
    from app.adapters.registry import adapter_registry
    from app.services.provider_instances import ProviderConfig, runtime_env

    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UNRELATED_API_KEY", "never-forward")
    assert "deepseek-harness" in DRIVERS
    assert isinstance(adapter_registry.get_adapter({"adapterName": "deepseek-harness"}), ExternalProviderAdapter)

    instance = NewInstance(
        driverKind="deepseek-harness",
        displayName="DeepSeek Harness",
        apiKey="sk-ds-test",
        config=ProviderConfig(apiBaseUrl="https://api.deepseek.com", launchArgs=["--verbose"]),
    )
    command, defaults = AcpDriver("deepseek-harness").command(instance)
    assert command == ["dsh", "--profile", "acp", "--verbose"]
    assert defaults == {}

    env = runtime_env("pi_dsh", instance)
    assert env["DSH_HOME"].endswith("dsh-home")
    assert env["DEEPSEEK_API_KEY"] == "sk-ds-test"
    assert env["DEEPSEEK_BASE_URL"] == "https://api.deepseek.com"
    assert "UNRELATED_API_KEY" not in env


def test_workbuddy_local_cli_and_credentials(monkeypatch, tmp_path):
    from app.services.provider_instances import detect_local_drivers, runtime_env

    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CODEBUDDY_API_KEY", "host-secret")
    monkeypatch.setattr("shutil.which", lambda name: "/bin/codebuddy" if name == "codebuddy" else None)
    assert {"driverKind": "workbuddy", "displayName": "WorkBuddy", "binaryPath": "/bin/codebuddy"} in detect_local_drivers()
    driver = AcpDriver("workbuddy")
    instance = NewInstance(driverKind="workbuddy", displayName="WorkBuddy")
    env = runtime_env("pi_wb", instance)
    assert "CODEBUDDY_API_KEY" not in env
    assert driver.runtime_command(instance, env)[0] == ["/bin/codebuddy", "--acp"]
    instance.config.binaryPath = "custom-cli"
    instance.apiKey = "instance-secret"
    isolated = runtime_env("pi_wb", instance)
    assert isolated["CODEBUDDY_API_KEY"] == "instance-secret"
    assert isolated["HOME"] != env["HOME"]
    assert driver.runtime_command(instance, isolated)[0] == ["custom-cli", "--acp"]
