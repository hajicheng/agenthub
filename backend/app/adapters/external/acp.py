from __future__ import annotations

import base64
import json
import re
from contextlib import suppress
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING

from app.adapters.external.rpc import RpcError, StdioClient
from app.config import REPO_ROOT
from app.services.env_policy import build_sandbox_env

if TYPE_CHECKING:
    from app.services.provider_instances import NewInstance

ACP_KINDS = ("antigravity", "fx", "kiro", "deepseek-harness", "acp-registry")
COMMANDS = {"antigravity": ("agy", "acp"), "fx": ("fx", "acp"),
            "kiro": ("kiro-cli", "acp", "--agent-engine=v3", "--auth-method=cli"),
            "deepseek-harness": ("dsh", "--profile", "acp")}
AUTH_REQUIRED = -32000
EFFORT_OPTIONS = {"thought_level", "thoughtLevel", "thinking", "effort", "reasoning",
                  "reasoning_effort", "reasoningEffort", "effortLevel"}


class AcpClient(StdioClient):
    loading = False

    def accept_notification(self, frame: dict) -> bool:
        if self.loading and frame.get("method") == "session/update":
            return frame.get("params", {}).get("update", {}).get("sessionUpdate") in (
                "available_commands_update", "config_option_update", "current_mode_update")
        return True

    async def initialize(self, vendor: str | None = None) -> None:
        client_caps = {"fs": {"readTextFile": True, "writeTextFile": True}, "terminal": True,
                       "elicitation": {"form": {}}}
        if vendor == "copilot-acp":
            client_caps["_meta"] = {"github.com/copilot": {"events": [
                "subagent.started", "subagent.completed", "subagent.failed"]}}
        self.info = await self.call("initialize", {
            "protocolVersion": 1, "clientInfo": {"name": "agenthub", "version": "1.0"},
            "clientCapabilities": client_caps})
        if self.info.get("protocolVersion") != 1:
            raise RpcError("Provider does not support ACP version 1")
        self.capabilities = self.info.get("agentCapabilities") or {}

    async def authenticate(self, method: str) -> dict:
        known = {entry["id"] for entry in self.info.get("authMethods", [])}
        if method not in known:
            raise ValueError("ACP authentication method was not advertised")
        return await self.call("authenticate", {"methodId": method}, timeout=300)


class AcpDriver:
    def __init__(self, kind: str) -> None:
        self.kind = kind

    def command(self, instance: NewInstance) -> tuple[list[str], dict[str, str]]:
        if self.kind == "acp-registry":
            config = instance.config
            if config.acpCommand:
                return [config.acpCommand, *config.launchArgs], {}
            if config.binaryPath:
                return [config.binaryPath, *config.launchArgs], {}
            if not config.acpAgentId or not config.acpVersion:
                raise FileNotFoundError("Configure a custom ACP command or an installed Registry agent and version")
            from app.services.acp_registry import acp_registry
            command, env = acp_registry.command(config.acpAgentId, config.acpVersion)
            return [*command, *config.launchArgs], env
        binary, *defaults = COMMANDS[self.kind]
        if self.kind == "antigravity" and instance.config.acpVersion and not instance.config.binaryPath:
            from app.services.antigravity_installation import binary as managed_binary
            binary = str(managed_binary(instance.config.acpVersion))
        return [instance.config.binaryPath or binary, *defaults, *instance.config.launchArgs], {}

    def runtime_command(self, instance: NewInstance, env: dict[str, str]) -> tuple[list[str], dict[str, str]]:
        command, defaults = self.command(instance)
        if self.kind == "antigravity":
            command.extend(["--gemini-dir", env["GEMINI_HOME"], "--app-data-dir", "antigravity-acp"])
        elif self.kind == "deepseek-harness" and not instance.config.binaryPath:
            from app.services.provider_instances import find_local_binary
            if resolved := find_local_binary("deepseek-harness", command[0]):
                command[0] = resolved
        return command, defaults

    async def open(self, instance: NewInstance, cwd: str, env: dict[str, str]) -> AcpClient:
        from app.adapters.external.drivers import launcher_with_env

        (binary, *args), defaults = self.runtime_command(instance, env)
        launch_argv, launch_env = launcher_with_env(binary)
        command = [*launch_argv, *args]
        merged_defaults = {**defaults, **launch_env}
        client = await AcpClient.start(command, cwd, build_sandbox_env(merged_defaults, env))
        client.runtime_secrets = tuple(v for v in (*merged_defaults.values(), *instance.env.values()) if v)
        client.binary_path = launch_argv[0]
        client.profile = Path(env["HOME"]) if env.get("HOME") else None
        client.kimi_home = Path(env.get("KIMI_CODE_HOME") or client.profile / ".kimi-code") if client.profile else None
        try:
            await client.initialize(instance.config.acpAgentId or self.kind)
            if self.kind == "antigravity":
                version = (client.info.get("agentInfo") or {}).get("version") or ""
                parsed = re.match(r"^(\d+)\.(\d+)\.(\d+)", version)
                if parsed and tuple(map(int, parsed.groups())) < (1, 5, 1):
                    raise RpcError("Antigravity CLI 1.5.1 or newer is required for external ACP clients", -32001)
        except BaseException:
            await client.close()
            raise
        return client

    async def probe(self, client: AcpClient, cwd: str, instance: NewInstance) -> dict:
        runtime = AcpSessionRuntime(client, instance, cwd)
        methods = [{"id": method["id"], "label": method.get("name", method["id"]),
                    "kind": "cli_login" if method.get("type") == "terminal" else
                            "api_key" if (method.get("type") or method["id"]) in ("api_key", "apiKey") else "oauth"}
                   for method in client.info.get("authMethods", [])]
        authenticated = True
        state = {}
        try:
            thread, _, state = await runtime.open(None)
            if "delete" in runtime.sessions:
                with suppress(RpcError, TimeoutError):
                    await client.call("session/delete", {"sessionId": thread, "cwd": cwd}, timeout=5)
        except RpcError as exc:
            if exc.code != AUTH_REQUIRED and not any(s in str(exc).lower() for s in ("auth", "login", "sign in")):
                raise
            authenticated = False
        catalog = state.get("models") or {}
        models = [{"id": m["modelId"], "name": m.get("name", m["modelId"])}
                  for m in catalog.get("availableModels", [])]
        config_options = select_options(state.get("configOptions") or [])
        if not models:
            for option in config_options:
                if option.get("category") == "model":
                    current_model = option.get("currentValue")
                    models.extend({
                        "id": o["value"],
                        "name": o.get("name", o["value"]),
                        **({"isDefault": True} if current_model and o["value"] == current_model else {}),
                    } for o in config_choices(option) if "value" in o)
        effort_levels = next((
            [choice["value"] for choice in config_choices(option) if isinstance(choice.get("value"), str)]
            for option in config_options if option_category(option) == "thought_level"
        ), [])
        if effort_levels:
            for model in models:
                model["effortLevels"] = effort_levels
        slash = runtime.commands()
        skills = [{"name": command["name"], "description": command.get("description"), "source": "workspace"}
                  for command in slash if command.get("_meta", {}).get("skill")]
        if self.kind == "antigravity" and client.profile:
            roots = [(Path(cwd) / ".agents" / "skills", "workspace"),
                     (client.profile / ".gemini" / "config" / "skills", "user"),
                     (client.profile / ".gemini" / "antigravity-cli" / "skills", "user")]
            known = {skill["name"] for skill in skills}
            for path, source in roots:
                if not path.is_dir() or path.resolve() != path:
                    continue
                for entry in islice(path.iterdir(), 256):
                    skill = entry / "SKILL.md"
                    if entry.name not in known and skill.is_file() and skill.resolve() == skill:
                        known.add(entry.name)
                        skills.append({"name": entry.name, "source": source})
        return {"auth": {"authenticated": authenticated, "authMethods": methods}, "models": models,
                "binaryPath": client.binary_path, "installedVersion": (client.info.get("agentInfo") or {}).get("version"),
                "capabilities": runtime.capability_snapshot(), "configOptions": state.get("configOptions", []),
                "slashCommands": slash, "skills": skills,
                **({"effortLevels": effort_levels} if effort_levels and not models else {})}


def select_options(options: list[dict]) -> list[dict]:
    return [{**opt, **(opt.get("select") or {})} for opt in options if isinstance(opt, dict)]


def option_category(option: dict) -> str | None:
    category = option.get("category") or option.get("id")
    return "thought_level" if category in EFFORT_OPTIONS or option.get("id") in EFFORT_OPTIONS else category


def config_choices(option: dict):
    for choice in option.get("options") or []:
        if isinstance(choice, dict):
            if "value" in choice:
                yield choice
            else:
                yield from (item for item in choice.get("options") or [] if isinstance(item, dict))


class AcpSessionRuntime:
    def __init__(self, client: AcpClient, instance: NewInstance, cwd: str) -> None:
        self.client, self.instance, self.cwd = client, instance, cwd
        self.kind = instance.driverKind
        self.vendor = instance.config.acpAgentId or self.kind
        self.thread: str | None = None
        self.meta = client.capabilities.get("_meta") or {}
        self.sessions = client.capabilities.get("sessionCapabilities") or {}

    @property
    def can_steer(self) -> bool:
        return self.vendor == "kiro" or (self.vendor == "fx" and self.meta.get("fx", {}).get("steering") is True)

    @property
    def can_compact(self) -> bool:
        return self.vendor == "kiro" and "_kiro/session/compact" in self.meta.get("kiro", {}).get("extensionMethods", [])

    def capability_snapshot(self) -> dict:
        from app.adapters.external.drivers import capabilities
        result = capabilities(self.kind)
        result["threads"].update(canResumeThread=bool(self.client.capabilities.get("loadSession")),
                                 canCompactThread=self.can_compact, canForkThread=self.sessions.get("fork") is not None)
        result["sessions"]["canResumeAfterRestart"] = result["threads"]["canResumeThread"]
        result["turns"]["supportsActiveSteering"] = self.can_steer
        return result

    def mcp(self, url: str, token: str) -> list[dict]:
        transports = self.client.capabilities.get("mcpCapabilities") or {}
        if self.vendor == "copilot-acp" or (transports.get("http") and self.vendor not in ("claude-acp", "droid-acp", "kimi-acp")):
            return [{"type": "http", "name": "agenthub", "url": url,
                     "headers": [{"name": "Authorization", "value": "Bearer " + token}]}]
        from app.adapters.external.drivers import executable
        return [{"name": "agenthub", "command": executable("node"),
                 "args": [str(REPO_ROOT / "scripts/provider-bridge/mcp-stdio.mjs")],
                 "env": [{"name": "AGENTHUB_MCP_URL", "value": url}, {"name": "AGENTHUB_MCP_TOKEN", "value": token}]}]

    async def open(self, thread: str | None, mcp_servers: list[dict] | None = None) -> tuple[str, bool, dict]:
        params = {"cwd": self.cwd, "mcpServers": mcp_servers or []}
        if thread and self.client.capabilities.get("loadSession"):
            self.client.loading = True
            try:
                state = await self.client.call("session/load", {**params, "sessionId": thread})
            except RpcError as exc:
                if exc.code == AUTH_REQUIRED:
                    raise
                self.client.drain_notifications()
            else:
                self.thread = thread
                return thread, True, state or {}
            finally:
                self.client.loading = False
        state = await self.client.call("session/new", params)
        self.thread = state["sessionId"]
        return self.thread, False, state

    async def configure(self, state: dict, options: dict, model: str | None) -> None:
        requested = {"model": model, "thought_level": options.get("reasoningEffort"),
                     "mode": options.get("acpMode") or options.get("interactionMode"),
                     "agent": options.get("agent"), "autopilot": options.get("autopilot")}
        extra = options.get("acpConfig")
        extra = extra if isinstance(extra, dict) else {}
        for opt in select_options(state.get("configOptions") or []):
            config_id = opt.get("id")
            if not isinstance(config_id, str):
                continue
            value = requested.pop(option_category(opt), None)
            if value is None and isinstance(custom_value := extra.get(config_id), str):
                choices = list(config_choices(opt))
                if not choices or any(choice.get("value") == custom_value for choice in choices):
                    value = custom_value
            if value is not None and value != opt.get("currentValue"):
                await self.client.call("session/set_config_option", {"sessionId": self.thread,
                                       "configId": config_id, "value": value})
        if (mode := requested.get("mode")) and state.get("modes"):
            await self.client.call("session/set_mode", {"sessionId": self.thread, "modeId": mode})
        if (model := requested.get("model")) and state.get("models"):
            await self.client.call("session/set_model", {"sessionId": self.thread, "modelId": model})

    def commands(self) -> list[dict]:
        return [command for frame in self.client.drain_notifications()
                if frame and frame.get("method") == "session/update"
                for command in frame.get("params", {}).get("update", {}).get("availableCommands", [])]

    async def prompt(self, blocks: list[dict]) -> dict:
        before = self.kimi_offsets() if self.vendor == "kimi-acp" else {}
        try:
            result = await self.client.call("session/prompt", {"sessionId": self.thread, "prompt": blocks}, timeout=3600)
        except RpcError as exc:
            if self.vendor == "mistral-vibe" and exc.code == -31001:
                raise RpcError(f"Mistral Vibe usage limit reached: {exc}", exc.code) from exc
            raise
        if self.vendor == "kimi-acp" and result.get("stopReason") == "end_turn":
            self.check_kimi_failure(before)
        return result

    def kimi_offsets(self) -> dict[Path, int]:
        if not self.client.kimi_home or not self.thread or not re.fullmatch(r"[\w-]{1,128}", self.thread):
            return {}
        root = self.client.kimi_home.resolve() / "sessions"
        if not root.is_dir() or root.resolve() != root:
            return {}
        files = {}
        for folder in islice(root.iterdir(), 1024):
            journal = folder / self.thread / "agents" / "main" / "wire.jsonl"
            try:
                if journal.is_file() and journal.resolve() == journal:
                    files[journal] = journal.stat().st_size
            except OSError:
                continue
        return files

    def check_kimi_failure(self, before: dict[Path, int]) -> None:
        for journal, size in self.kimi_offsets().items():
            offset = max(before.get(journal, 0), size - 65536)
            try:
                with journal.open("rb") as handle:
                    handle.seek(offset)
                    lines = handle.read(65536).splitlines()
            except OSError:
                continue
            for line in reversed(lines):
                if b'"turn.ended"' not in line:
                    continue
                try:
                    ended = json.loads(line)
                except ValueError:
                    continue
                if ended.get("type") == "turn.ended" and ended.get("agentId") == "main":
                    if ended.get("reason") == "failed":
                        error = (ended.get("error") or {}).get("message", "Kimi turn failed")
                        raise RpcError(self.client.diagnostic(str(error)))
                    return

    async def cancel(self) -> None:
        await self.client.send({"method": "session/cancel", "params": {"sessionId": self.thread}})

    async def steer(self, text: str) -> None:
        if self.vendor == "fx" and self.can_steer:
            await self.client.call("session/prompt", {"sessionId": self.thread, "prompt": [{"type": "text", "text": text}],
                                                     "_meta": {"fx": {"steer": True}}}, timeout=10)
        elif self.vendor == "kiro":
            result = await self.client.call("_session/steer", {"sessionId": self.thread, "message": text}, timeout=10)
            if result.get("queued") is not True:
                raise RpcError("Kiro did not accept the steering input")

    async def control(self, action: str, thread: str, target: str | None) -> str:
        if action == "compact" and self.can_compact:
            if not (await self.client.call("_kiro/session/compact", {"sessionId": thread}, timeout=120)).get("success"):
                raise RpcError("Kiro compaction failed")
        elif action == "fork" and self.sessions.get("fork") is not None:
            params = {"sessionId": thread, "cwd": self.cwd, "mcpServers": []}
            if target:
                if self.vendor != "kiro" or self.sessions["fork"].get("_meta", {}).get("kiro", {}).get("messageId") is not True:
                    raise ValueError("Provider did not advertise turn-specific forks")
                params["_meta"] = {"kiro": {"messageId": target}}
            return (await self.client.call("session/fork", params))["sessionId"]
        else:
            raise ValueError(f"ACP provider does not support {action}")
        return thread


def prompt_blocks(inp, prompt: str, client: AcpClient) -> list[dict]:
    blocks = [{"type": "text", "text": prompt}]
    for attachment in inp.attachments:
        path = Path(attachment.abs_path)
        if (attachment.kind == "image" and inp.supports_vision and path.stat().st_size <= 10 * 1024 * 1024
                and client.capabilities.get("promptCapabilities", {}).get("image")):
            blocks.append({"type": "image", "mimeType": attachment.mime_type,
                           "data": base64.b64encode(path.read_bytes()).decode("ascii")})
        else:
            blocks.append({"type": "text", "text": f"Attachment: {path}"})
    return blocks
