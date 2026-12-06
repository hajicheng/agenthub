import asyncio
import os
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from app.adapters.external.acp import ACP_KINDS, AcpDriver
from app.adapters.external.opencode import OpenCodeDriver
from app.adapters.external.pi import PiDriver
from app.adapters.external.rpc import RpcError, StdioClient
from app.config import REPO_ROOT

if TYPE_CHECKING:
    from app.services.provider_instances import NewInstance


def codex_policy(approval_mode: str, workspace_mode: str, config: dict | None = None) -> dict:
    # Keep approval callbacks available for commands that AgentHub requires a human to review.
    if workspace_mode not in ("sandbox", "local"):
        raise ValueError("Unknown workspace mode for Codex")
    writable = approval_mode != "ask"
    policy = {"approvalPolicy": "untrusted", "sandbox": "workspace-write" if writable else "read-only"}
    settings = dict(config or {})
    if os.name == "nt" and writable:
        # Codex otherwise silently falls back to read-only on Windows.
        settings["windows"] = {"sandbox": "unelevated"}
    if settings:
        policy["config"] = settings
    return policy


def launcher(name: str) -> list[str]:
    path = shutil.which(name)
    if not path:
        raise FileNotFoundError(f"Install {name} or configure binaryPath")
    if os.name == "nt" and Path(path).suffix.lower() in (".cmd", ".bat", ".ps1"):
        if Path(path).stem.lower() == "codex":
            vendor = Path(path).parent / "node_modules/@openai/codex"
            binary = next(vendor.glob("node_modules/@openai/codex-win32-*/vendor/*/bin/codex.exe"), None)
            if binary:
                return [str(binary)]
        shim = Path(path)
        with shim.open(encoding="utf-8-sig", errors="replace") as handle:
            script = handle.read(65536)
        for relative in re.findall(r'"(?:%dp0%|%~dp0)[\\/]*([^"%\r\n]+\.(?:exe|c?m?js))"', script, re.I):
            target = (shim.parent / relative).resolve()
            if not target.is_file() or target.name.lower() == "node.exe":
                continue
            if target.suffix.lower() == ".exe":
                return [str(target)]
            node = shim.parent / "node.exe"
            return [str(node) if node.is_file() else executable("node"), str(target)]
        raise ValueError("Unrecognized Windows provider launcher. Configure binaryPath to its executable or Node entry point")
    if Path(path).suffix.lower() in (".js", ".cjs", ".mjs"):
        return [executable("node"), path]
    return [path]


def executable(name: str) -> str:
    return launcher(name)[-1]


class CodexAppServerClient(StdioClient):
    async def initialize(self) -> None:
        result = await self.call("initialize", {"clientInfo": {"name": "agenthub", "version": "1.0"},
                                       "capabilities": {"experimentalApi": True}})
        self.user_agent = result.get("userAgent", "")
        await self.send({"method": "initialized"})

    async def unload_thread(self, thread_id: str) -> bool:
        try:
            async with asyncio.timeout(3):
                reply = await self.call("thread/unsubscribe", {"threadId": thread_id})
                if reply.get("status") == "notLoaded":
                    return True
                while frame := await self.notifications.get():
                    if frame["method"] == "thread/closed" and frame["params"].get("threadId") == thread_id:
                        return True
        except (TimeoutError, RpcError):
            pass
        return False


class CodexDriver:
    kind = "codex"

    async def open(self, instance: "NewInstance", cwd: str, env: dict[str, str]) -> CodexAppServerClient:
        command = [*launcher(instance.config.binaryPath or "codex"), "app-server", *instance.config.launchArgs]
        client = await CodexAppServerClient.start(command, cwd, env)
        try:
            await client.initialize()
        except BaseException:
            await client.close()
            raise
        return client

    async def probe(self, client: CodexAppServerClient, cwd: str, instance: "NewInstance") -> dict:
        account = await client.call("account/read", {"refreshToken": False})
        authenticated = bool(instance.apiKey or account.get("account") or not account.get("requiresOpenaiAuth", True))

        async def optional_catalog(method: str, params: dict | None = None) -> dict:
            try:
                return await client.call(method, params)
            except (RpcError, TimeoutError):
                return {}

        models = await optional_catalog("model/list") if authenticated else {}
        skills = await optional_catalog("skills/list", {"cwds": [cwd]}) if authenticated else {}
        return {"binaryPath": executable(instance.config.binaryPath or "codex"),
                "installedVersion": client.user_agent.split(" ")[0].split("/")[-1],
                "auth": {"authenticated": authenticated,
                         "authMethods": [{"id": "chatgpt", "label": "ChatGPT", "kind": "oauth"}]},
                "models": [{"id": m["id"], "name": m.get("displayName", m["id"]), "isDefault": m.get("isDefault", False)}
                           for m in models.get("data", [])],
                "skills": [{"name": s["name"], "description": s.get("description"), "source": "workspace"}
                           for group in skills.get("data", []) for s in group.get("skills", [])]}


class ClaudeCodeCliDriver:
    kind = "claude-code-cli"

    async def open(self, instance: "NewInstance", cwd: str, env: dict[str, str]) -> StdioClient:
        if instance.config.binaryPath:
            executable(instance.config.binaryPath)
        if not (REPO_ROOT / "scripts/provider-bridge/node_modules/@anthropic-ai/claude-agent-sdk").is_dir():
            raise FileNotFoundError("Install the provider bridge workspace dependencies with pnpm")
        return await StdioClient.start([executable("node"), str(REPO_ROOT / "scripts/provider-bridge/worker.mjs")], cwd, env)

    async def probe(self, client: StdioClient, cwd: str, instance: "NewInstance") -> dict:
        return await client.call("driver.probe", {"cwd": cwd, "binaryPath": claude_binary(instance.config.binaryPath),
                                                  "launchArgs": instance.config.launchArgs})


class CursorDriver:
    kind = "cursor"

    async def open(self, instance: "NewInstance", cwd: str, env: dict[str, str]) -> StdioClient:
        if instance.config.binaryPath:
            executable(instance.config.binaryPath)
        if not (REPO_ROOT / "scripts/provider-bridge/node_modules/@cursor/sdk").is_dir():
            raise FileNotFoundError("Install the provider bridge workspace dependencies with pnpm")
        return await StdioClient.start([executable("node"), str(REPO_ROOT / "scripts/provider-bridge/cursor-worker.mjs")], cwd, env)

    async def probe(self, client: StdioClient, cwd: str, instance: "NewInstance") -> dict:
        return await client.call("driver.probe", {"cwd": cwd, "binaryPath": instance.config.binaryPath,
                                                  "launchArgs": instance.config.launchArgs})


class MuseDriver:
    kind = "muse"

    async def open(self, instance: "NewInstance", cwd: str, env: dict[str, str]) -> StdioClient:
        if instance.config.binaryPath:
            executable(instance.config.binaryPath)
        if not (REPO_ROOT / "scripts/provider-bridge/node_modules/@muse-code/sdk").is_dir():
            raise FileNotFoundError("Install the provider bridge workspace dependencies with pnpm")
        return await StdioClient.start([executable("node"), str(REPO_ROOT / "scripts/provider-bridge/muse-worker.mjs")], cwd, env)

    async def probe(self, client: StdioClient, cwd: str, instance: "NewInstance") -> dict:
        return await client.call("driver.probe", {"cwd": cwd, "binaryPath": instance.config.binaryPath,
                                                  "launchArgs": instance.config.launchArgs})


BRIDGE_KINDS = ("claude-code-cli", "cursor", "muse")

DRIVERS = {d.kind: d for d in (
    CodexDriver(), ClaudeCodeCliDriver(), OpenCodeDriver(), PiDriver(), CursorDriver(), MuseDriver(),
    *(AcpDriver(kind) for kind in ACP_KINDS),
)}


def claude_binary(configured: str | None) -> str | None:
    if configured:
        return executable(configured)
    if os.name == "nt" and shutil.which("claude"):
        return executable("claude")
    return None


def capabilities(kind: str) -> dict[str, dict[str, bool]]:
    acp = kind in ACP_KINDS
    return {
        "sessions": {
            "supportsModelSwitchInSession": kind in ("opencode", "pi", "cursor", "muse"),
            "supportsRuntimeModeSwitchInSession": True,
            "supportsProviderHandoff": True,
            "canResumeAfterRestart": True,
        },
        "threads": {
            "canResumeThread": True,
            "canForkThread": kind in ("codex", "claude-code-cli", "kiro", "opencode"),
            "canRollbackThread": kind in ("codex", "cursor"),
            "canCompactThread": kind in ("codex", "claude-code-cli", "kiro", "opencode", "pi", "muse"),
        },
        "turns": {
            "supportsActiveSteering": kind in ("codex", "claude-code-cli", "fx", "kiro", "pi", "cursor", "muse"),
            "activeSteeringAcceptsAttachments": kind in ("codex", "claude-code-cli"),
            "supportsInterrupt": True,
        },
        "tools": {
            "supportsMcpInjection": True,
            "supportsApprovalBridge": True,
            "supportsUserQuestions": True,
        },
        "subagents": {
            "supportsSubagents": True,
            "emitsSubagentLifecycle": True,
        },
    }
