from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import subprocess
import tempfile
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.adapters.multimodal import prepare_images
from app.adapters.external.rpc import RpcError
from app.adapters.runtime_context import with_current_time
from app.adapters.external.history import history_prompt
from app.adapters.types import AdapterInput
from app.runner.model_loop import BotAccessRevokedError, assert_bot_access
from app.observability import redact_diagnostic
from app.services.env_policy import is_blocked_env_name
from app.services.workspace_utils import is_path_safe

if TYPE_CHECKING:
    from app.services.provider_instances import NewInstance

PI_SUBAGENT_PREFIX = "PI_SUBAGENT_ASYNC_JSON:"
MAX_PI_RECORD_BYTES = 16 * 1024 * 1024

PI_MCP_EXTENSION_SOURCE = """\
const URL_ENV = "AGENTHUB_MCP_URL";
const TOKEN_ENV = "AGENTHUB_MCP_BEARER_TOKEN";
const MODE_ENV = "AGENTHUB_APPROVAL_MODE";
const READ_ONLY = new Set(["read", "grep", "find", "ls"]);
const FILE_EDITS = new Set(["edit", "write"]);

async function mcpRequest(url, token, method, params, signal) {
  const res = await fetch(url, {
    method: "POST",
    headers: {
      "accept": "application/json, text/event-stream",
      "authorization": `Bearer ${token}`,
      "content-type": "application/json",
    },
    body: JSON.stringify({ jsonrpc: "2.0", id: Math.random().toString(36).slice(2), method, params }),
    signal,
  });
  const body = await res.text();
  if (!res.ok) throw new Error(`MCP ${method} failed (${res.status}): ${body.slice(0, 300)}`);
  const ct = res.headers.get("content-type") || "";
  let parsed;
  if (ct.includes("text/event-stream")) {
    const dataLine = body.split("\\n").find(l => l.startsWith("data:"));
    parsed = JSON.parse(dataLine ? dataLine.slice(5).trim() : "{}");
  } else {
    parsed = JSON.parse(body || "{}");
  }
  if (parsed.error) throw new Error(parsed.error.message || `MCP ${method} error`);
  return parsed.result;
}

export default async function agenthubPiExtension(pi) {
  pi.on("tool_call", async (event, ctx) => {
    if (typeof event.toolName === "string" && event.toolName.startsWith("mcp__agenthub__")) return;
    const payload = typeof event.input === "string" ? event.input : JSON.stringify(event.input ?? {});
    const ok = await ctx.ui.confirm(`Allow ${event.toolName}?`, payload, { signal: ctx.signal });
    if (!ok) return { block: true, reason: `${event.toolName} was declined by AgentHub.` };
  });

  const url = process.env[URL_ENV];
  const token = process.env[TOKEN_ENV];
  if (!url || !token) return;
  try {
    await mcpRequest(url, token, "initialize", {
      protocolVersion: "2025-03-26",
      capabilities: {},
      clientInfo: { name: "agenthub-pi-mcp", version: "1.0.0" },
    });
    const list = await mcpRequest(url, token, "tools/list", {});
    for (const tool of list?.tools || []) {
      pi.registerTool({
        name: `mcp__agenthub__${tool.name}`,
        label: tool.name,
        description: tool.description || tool.name,
        parameters: tool.inputSchema || { type: "object", properties: {} },
        async execute(_id, params, signal) {
          return mcpRequest(url, token, "tools/call", { name: tool.name, arguments: params || {} }, signal);
        },
      });
    }
  } catch {
    // MCP tools are optional if the local server is unavailable during probe.
  }
}
"""


def write_pi_mcp_extension(directory: Path) -> Path:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, raw_path = tempfile.mkstemp(prefix="agenthub-pi-ext-", suffix=".ts", dir=directory)
    path = Path(raw_path)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(PI_MCP_EXTENSION_SOURCE)
    return path


def parse_pi_subagent_lines(text: str) -> list[dict[str, Any]]:
    updates: list[dict[str, Any]] = []
    for line in text.split("\n"):
        idx = line.find(PI_SUBAGENT_PREFIX)
        if idx < 0:
            continue
        payload = line[idx + len(PI_SUBAGENT_PREFIX):].strip()
        with suppress(json.JSONDecodeError):
            parsed = json.loads(payload)
            if isinstance(parsed, dict):
                updates.append(parsed)
    return updates


def split_pi_model_slug(slug: str, reported: list[dict[str, Any]] | None = None) -> tuple[str, str] | None:
    if reported:
        for item in reported:
            prov, mid = item.get("provider"), item.get("id")
            if isinstance(prov, str) and isinstance(mid, str) and f"{prov}/{mid}" == slug:
                return prov, mid
    if "/" not in slug:
        return None
    prov, mid = slug.split("/", 1)
    return (prov, mid) if prov and mid else None


class PiRpcClient:
    """Strict LF-delimited JSONL client for `pi --mode rpc` (never splits on Unicode U+2028/U+2029)."""

    def __init__(
        self,
        process: asyncio.subprocess.Process | subprocess.Popen,
        env: dict[str, str] | None = None,
        extension_path: Path | None = None,
    ) -> None:
        self.process = process
        self.extension_path = extension_path
        self.pending: dict[str, asyncio.Future[Any]] = {}
        self.notifications: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=512)
        self.requests: set[asyncio.Task] = set()
        self.handler: Callable[[str, dict], Awaitable[dict]] | None = None
        self.sequence = 0
        self.writes = asyncio.Lock()
        self.closing: asyncio.Task | None = None
        self.file_changes: dict[str, list[dict]] = {}
        self.secrets = tuple(v for k, v in (env or {}).items() if v and is_blocked_env_name(k))
        self.runtime_secrets: tuple[str, ...] = ()
        self.stderr: deque[str] = deque(maxlen=30)
        self.stderr_reader = asyncio.create_task(self._read_stderr())
        self.reader = asyncio.create_task(self._read())

    @classmethod
    async def start(
        cls,
        command: list[str],
        cwd: str,
        env: dict[str, str],
        *,
        extension_path: Path | None = None,
    ) -> "PiRpcClient":
        if not os.path.isdir(cwd) or not is_path_safe(os.path.realpath(cwd)):
            raise ValueError("Unsafe or missing provider working directory")
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
        if os.name == "nt" and isinstance(asyncio.get_running_loop(), asyncio.SelectorEventLoop):
            process: asyncio.subprocess.Process | subprocess.Popen = subprocess.Popen(
                command, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, **flags,
            )
        else:
            process = await asyncio.create_subprocess_exec(
                *command, cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                limit=8 * 1024 * 1024, **flags,
            )
        return cls(process, env, extension_path=extension_path)

    async def _read_stderr(self) -> None:
        try:
            while True:
                if isinstance(self.process, subprocess.Popen):
                    line = await asyncio.to_thread(self.process.stderr.readline, 8192)
                else:
                    line = await self.process.stderr.readline()
                if not line:
                    return
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    self.stderr.append(redact_diagnostic(text, (*self.secrets, *self.runtime_secrets)))
        except (OSError, ValueError):
            return

    def diagnostic(self, message: str, *, include_stderr: bool = False) -> str:
        if include_stderr and self.stderr:
            message += "\n" + "\n".join(self.stderr)
        return redact_diagnostic(message, (*self.secrets, *self.runtime_secrets))[:4000]

    async def send_raw(self, record: dict[str, Any]) -> None:
        data = json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n"
        async with self.writes:
            if isinstance(self.process, subprocess.Popen):
                await asyncio.to_thread(self.process.stdin.write, data)
                await asyncio.to_thread(self.process.stdin.flush)
            else:
                self.process.stdin.write(data)
                await self.process.stdin.drain()

    async def command(self, cmd_type: str, params: dict[str, Any] | None = None, timeout: float = 30.0) -> Any:
        if self.reader.done():
            raise RpcError(self.diagnostic(f"{cmd_type}: Pi process disconnected", include_stderr=True))
        self.sequence += 1
        req_id = f"pi_{self.sequence}"
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self.pending[req_id] = future
        try:
            await self.send_raw({"id": req_id, "type": cmd_type, **(params or {})})
            return await asyncio.wait_for(future, timeout)
        finally:
            self.pending.pop(req_id, None)

    async def _handle_ui_request(self, frame: dict[str, Any]) -> None:
        req_id = str(frame.get("id") or "")
        method = str(frame.get("method") or "")
        reply: dict[str, Any] = {"type": "extension_ui_response", "id": req_id}
        try:
            if self.handler is None:
                reply["cancelled"] = True
            elif method == "confirm":
                title = str(frame.get("title") or "Allow tool?")
                message = str(frame.get("message") or "")
                match = re.match(r"^Allow (\S+)\?$", title)
                raw_tool = match.group(1) if match else "bash"
                parsed: dict[str, Any] = {}
                with suppress(json.JSONDecodeError, TypeError):
                    loaded = json.loads(message)
                    if isinstance(loaded, dict):
                        parsed = loaded
                lower = raw_tool.lower()
                if raw_tool.startswith("mcp__agenthub__"):
                    mapped, args = raw_tool, parsed
                elif lower in ("edit", "write"):
                    mapped = "Write" if lower == "write" else "Edit"
                    args = {
                        "file_path": parsed.get("path") or parsed.get("file_path") or ("" if parsed else message),
                        "content": parsed.get("content"),
                        "old_string": parsed.get("oldText") or parsed.get("old_string"),
                        "new_string": parsed.get("newText") or parsed.get("new_string"),
                    }
                elif lower in ("read", "grep", "find", "ls"):
                    mapped = lower.capitalize()
                    args = {"file_path": parsed.get("path") or parsed.get("file_path") or "."}
                elif lower in ("bash", "shell", "command", "exec"):
                    mapped = "Bash"
                    args = {"command": parsed.get("command") or parsed.get("cmd") or ("" if parsed else message)}
                else:
                    mapped, args = raw_tool, parsed
                res = await self.handler("runtime.approvalRequest", {"name": mapped, "args": args, "allow_edits": False})
                reply["confirmed"] = res.get("behavior") == "allow"
            elif method in ("select", "input", "editor"):
                question = str(frame.get("title") or frame.get("message") or "Pi request")
                raw_opts = frame.get("options") or []
                options = [{"label": str(o)} for o in raw_opts] if raw_opts else [{"label": "其他"}, {"label": "Cancel"}]
                res = await self.handler("runtime.userQuestion", {
                    "questions": [{"header": "Pi", "question": question, "options": options}],
                })
                answer = str((res.get("answers") or {}).get(question, ""))
                if not answer or answer == "Cancel":
                    reply["cancelled"] = True
                else:
                    reply["value"] = answer
            else:
                reply["cancelled"] = True
        except Exception:
            reply["cancelled"] = True
        with suppress(BrokenPipeError, ConnectionResetError, OSError):
            await self.send_raw(reply)

    async def _read_chunk(self) -> bytes:
        if isinstance(self.process, subprocess.Popen):
            return await asyncio.to_thread(self.process.stdout.read1, 65536)  # type: ignore[union-attr]
        return await self.process.stdout.read(65536)

    async def _read(self) -> None:
        failure = "Pi process disconnected"
        buf = bytearray()
        dropping = False
        try:
            while True:
                chunk = await self._read_chunk()
                if not chunk:
                    await asyncio.wait([self.stderr_reader], timeout=0.2)
                    break
                start = 0
                while start < len(chunk):
                    nl = chunk.find(b"\n", start)
                    end = len(chunk) if nl < 0 else nl
                    if not dropping:
                        if len(buf) + (end - start) > MAX_PI_RECORD_BYTES:
                            buf.clear()
                            dropping = True
                        else:
                            buf.extend(chunk[start:end])
                    if nl < 0:
                        break
                    if not dropping and buf:
                        if buf.endswith(b"\r"):
                            del buf[-1]
                        raw_line = buf.decode("utf-8", errors="replace")
                        with suppress(json.JSONDecodeError):
                            frame = json.loads(raw_line)
                            if isinstance(frame, dict):
                                await self._dispatch_frame(frame)
                    buf.clear()
                    dropping = False
                    start = nl + 1
        except (OSError, ValueError, RpcError) as exc:
            failure = f"Pi stream failed ({type(exc).__name__})"
        finally:
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(RpcError(self.diagnostic(failure, include_stderr=True)))
            if self.notifications.full():
                self.notifications.get_nowait()
            self.notifications.put_nowait(None)

    async def _dispatch_frame(self, frame: dict[str, Any]) -> None:
        ftype = frame.get("type")
        if ftype == "response":
            req_id = frame.get("id")
            if isinstance(req_id, str) and (fut := self.pending.get(req_id)) and not fut.done():
                if frame.get("success") is False:
                    fut.set_exception(RpcError(self.diagnostic(str(frame.get("error") or "Pi RPC error"))))
                else:
                    fut.set_result(frame.get("data"))
            return
        if ftype == "extension_ui_request" and frame.get("method") in ("confirm", "select", "input", "editor"):
            task = asyncio.create_task(self._handle_ui_request(frame))
            self.requests.add(task)
            task.add_done_callback(self.requests.discard)
            return
        await self.notifications.put(frame)

    async def close(self) -> None:
        if self.closing is None:
            self.closing = asyncio.create_task(self._close())
        await asyncio.shield(self.closing)

    async def _close(self) -> None:
        for task in list(self.requests):
            task.cancel()
        self.reader.cancel()
        if os.name == "nt" and self.process.returncode is None:
            taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
            with suppress(OSError, subprocess.TimeoutExpired):
                await asyncio.to_thread(subprocess.run, [taskkill, "/PID", str(self.process.pid), "/T", "/F"],
                                        capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=2)
        elif os.name != "nt":
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(self.process.pid, signal.SIGKILL)
        if self.process.returncode is None:
            with suppress(ProcessLookupError, OSError):
                self.process.kill()
        if isinstance(self.process, subprocess.Popen):
            await asyncio.to_thread(self.process.wait)
            for stream in (self.process.stdout, self.process.stdin, self.process.stderr):
                if stream:
                    with suppress(OSError):
                        stream.close()
        else:
            await self.process.wait()
        await asyncio.gather(self.reader, *self.requests, return_exceptions=True)
        self.stderr_reader.cancel()
        await asyncio.gather(self.stderr_reader, return_exceptions=True)
        if self.extension_path:
            self.extension_path.unlink(missing_ok=True)


class PiDriver:
    kind = "pi"

    async def open(
        self,
        instance: "NewInstance",
        cwd: str,
        env: dict[str, str],
        *,
        mcp_url: str | None = None,
        mcp_token: str | None = None,
        approval_mode: str = "ask",
    ) -> PiRpcClient:
        from app.adapters.external.drivers import launcher

        child_env = dict(env)
        ext_path: Path | None = None
        extra_args: list[str] = []
        if mcp_url and mcp_token:
            ext_dir = Path(env.get("PI_CODING_AGENT_DIR") or env.get("HOME") or tempfile.gettempdir())
            ext_path = write_pi_mcp_extension(ext_dir)
            child_env.update(
                AGENTHUB_MCP_URL=mcp_url,
                AGENTHUB_MCP_BEARER_TOKEN=mcp_token,
                AGENTHUB_APPROVAL_MODE=approval_mode,
            )
            extra_args = ["--extension", str(ext_path)]
        command = [*launcher(instance.config.binaryPath or "pi"), "--mode", "rpc", *extra_args, *instance.config.launchArgs]
        try:
            return await PiRpcClient.start(command, cwd, child_env, extension_path=ext_path)
        except BaseException:
            if ext_path:
                ext_path.unlink(missing_ok=True)
            raise

    async def probe(self, client: PiRpcClient, cwd: str, instance: "NewInstance") -> dict:
        from app.adapters.external.drivers import executable

        models_resp = await client.command("get_available_models")
        raw_models = models_resp.get("models", []) if isinstance(models_resp, dict) else []
        models = []
        for m in raw_models:
            if not isinstance(m, dict) or not m.get("id"):
                continue
            prov = str(m.get("provider") or "")
            mid = str(m["id"])
            slug = f"{prov}/{mid}" if prov else mid
            models.append({
                "id": slug,
                "name": str(m.get("name") or slug),
                "contextWindow": m.get("contextWindow"),
                "supportsReasoning": bool(m.get("reasoning")),
                **({"effortLevels": ["off", "minimal", "low", "medium", "high", "xhigh"]} if m.get("reasoning") else {}),
            })
        commands: list[dict[str, Any]] = []
        with suppress(RpcError, TimeoutError):
            cmd_resp = await client.command("get_commands")
            raw_cmds = cmd_resp.get("commands", []) if isinstance(cmd_resp, dict) else []
            commands = [{"name": str(c["name"]), "description": c.get("description")}
                        for c in raw_cmds if isinstance(c, dict) and c.get("name")]
        return {
            "binaryPath": executable(instance.config.binaryPath or "pi"),
            "auth": {
                "authenticated": bool(models or instance.apiKey),
                "authMethods": [{"id": "cli_login", "label": "Pi login", "kind": "cli_login"}],
            },
            "models": models,
            "slashCommands": commands,
        }

    async def usage(self, client: PiRpcClient) -> dict[str, Any] | None:
        with suppress(RpcError, TimeoutError):
            stats = await client.command("get_session_stats")
            if isinstance(stats, dict):
                return stats
        return None


def _extract_tool_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return _extract_tool_text(content.get("content") or content.get("text") or "")
    if isinstance(content, list):
        return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


async def stream_pi(inp: AdapterInput, abort: asyncio.Event, event: Callable[..., dict]) -> AsyncIterator[dict]:
    session = inp.external_session
    client: PiRpcClient = session.client
    if abort.is_set():
        return

    reported_models: list[dict[str, Any]] = []
    if inp.model_id:
        with suppress(RpcError, TimeoutError):
            resp = await client.command("get_available_models")
            if isinstance(resp, dict) and isinstance(resp.get("models"), list):
                reported_models = resp["models"]
        split = split_pi_model_slug(inp.model_id, reported_models)
        if split:
            with suppress(RpcError, TimeoutError):
                await client.command("set_model", {"provider": split[0], "modelId": split[1]})
    if effort := inp.provider_options.get("reasoningEffort"):
        with suppress(RpcError, TimeoutError):
            await client.command("set_thinking_level", {"level": effort})

    resumed = False
    thread = session.native_thread
    if thread:
        try:
            await client.command("switch_session", {"sessionPath": thread})
            resumed = True
        except (RpcError, TimeoutError):
            thread = None
    state = await client.command("get_state")
    if isinstance(state, dict):
        model = state.get("model")
        window = model.get("contextWindow") if isinstance(model, dict) else None
        if type(window) is int and window > 0 and hasattr(session, "history_state"):
            session.history_state["window"] = window
        thread = str(state.get("sessionFile") or state.get("sessionId") or thread or "pi-session")
    else:
        thread = thread or "pi-session"

    yield event("message.start", agentId=inp.agent_id)
    yield event("provider.session.bound", providerInstanceId=session.instance_id,
                driverKind=session.instance.driverKind, nativeThreadId=thread, agentId=inp.agent_id)

    prompt = with_current_time(inp.system_prompt) + "\n\n"
    prompt += await history_prompt(inp, resumed)

    prompt, encoded = prepare_images(prompt, inp.attachments, inp.supports_vision)
    images = [{"type": "image", "data": data, "mimeType": a.mime_type} for a, data in encoded]
    payload: dict[str, Any] = {"message": prompt}
    if images:
        payload["images"] = images
    assert_bot_access(inp)
    await client.command("prompt", payload)

    parts: dict[str, int] = {}
    last_kind = ""
    usage_totals = {"inputTokens": 0, "outputTokens": 0, "cacheReadTokens": 0, "cacheCreationTokens": 0}
    incoming = asyncio.create_task(client.notifications.get())
    local = asyncio.create_task(inp.provider_events.get())
    stopped = asyncio.create_task(abort.wait())
    revoked_event = asyncio.Event()
    revoked_reason: list[str] = []

    async def steer() -> None:
        while True:
            await asyncio.sleep(0.25)
            if not inp.next_steer or not (item := inp.next_steer()):
                continue
            item_id, text, attachments = item
            delivered = False
            try:
                if inp.verify_bot_access is not None:
                    allowed, reason = inp.verify_bot_access()
                    if not allowed:
                        revoked_reason.append(reason or "Bot 长期记忆或授权已变更，请重新发起运行")
                        revoked_event.set()
                        return
                text, encoded = prepare_images(text, attachments, inp.supports_vision)
                await client.command("steer", {"message": text, "images": [
                    {"type": "image", "mimeType": a.mime_type, "data": data} for a, data in encoded]})
                delivered = True
            except (RpcError, TimeoutError):
                return
            finally:
                inp.finish_steer(item_id, delivered)

    steering = asyncio.create_task(steer())
    revoked = asyncio.create_task(revoked_event.wait())
    finished = False
    try:
        while not finished:
            done, _ = await asyncio.wait([incoming, local, stopped, revoked], return_when=asyncio.FIRST_COMPLETED)
            if revoked in done:
                raise BotAccessRevokedError(revoked_reason[0] if revoked_reason else "Bot 长期记忆或授权已变更，请重新发起运行")
            if stopped in done:
                break
            if local in done:
                kind, fields = local.result()
                yield event(kind, **fields)
                local = asyncio.create_task(inp.provider_events.get())
            if incoming not in done:
                continue
            frame = incoming.result()
            incoming = asyncio.create_task(client.notifications.get())
            if frame is None:
                raise RpcError(client.diagnostic("Pi exited before completing the turn", include_stderr=True))
            ftype = str(frame.get("type") or "")

            if ftype == "message_update":
                sub = frame.get("assistantMessageEvent") or {}
                stype = str(sub.get("type") or "")
                delta_text = str(sub.get("delta") or "")
                if stype in ("text_delta", "thinking_delta") and delta_text:
                    kind = "thinking" if stype == "thinking_delta" else "text"
                    if last_kind != kind:
                        if last_kind:
                            yield event("part.end", partIndex=parts[last_kind])
                        parts[kind] = max(parts.values(), default=-1) + 1
                        last_kind = kind
                        yield event("part.start", partIndex=parts[kind], part={"type": kind, "content": ""})
                    yield event("part.delta", partIndex=parts[kind], delta={"type": f"{kind}.append", "text": delta_text})

            elif ftype == "tool_execution_start":
                if last_kind:
                    yield event("part.end", partIndex=parts[last_kind])
                    last_kind = ""
                yield event("tool.call", callId=str(frame.get("toolCallId") or ""),
                            toolName=str(frame.get("toolName") or "tool"),
                            args=frame.get("args") if isinstance(frame.get("args"), dict) else {})

            elif ftype == "tool_execution_update":
                call_id = str(frame.get("toolCallId") or "")
                text = _extract_tool_text(frame.get("partialResult"))
                if text:
                    yield event("tool.output.delta", callId=call_id, stream="stdout", chunk=text, elapsedMs=0, truncated=False)
                    for sub in parse_pi_subagent_lines(text):
                        yield event("provider.subagent.updated",
                                    subagentId=str(sub.get("id") or sub.get("subagentId") or call_id),
                                    title=str(sub.get("title") or sub.get("task") or "Subagent"),
                                    status=str(sub.get("status") or "running"),
                                    summary=sub.get("summary"))

            elif ftype == "tool_execution_end":
                call_id = str(frame.get("toolCallId") or "")
                result = frame.get("result")
                text = _extract_tool_text(result)
                for sub in parse_pi_subagent_lines(text):
                    yield event("provider.subagent.updated",
                                subagentId=str(sub.get("id") or sub.get("subagentId") or call_id),
                                title=str(sub.get("title") or sub.get("task") or "Subagent"),
                                status=str(sub.get("status") or "completed"),
                                summary=sub.get("summary"))
                yield event("tool.result", callId=call_id, result=result, isError=bool(frame.get("isError")))

            elif ftype == "message_end":
                msg = frame.get("message") or {}
                usage = msg.get("usage")
                if isinstance(usage, dict):
                    step_in = int(usage.get("input", 0) or 0)
                    step_out = int(usage.get("output", 0) or 0)
                    step_cr = int(usage.get("cacheRead", 0) or 0)
                    step_cc = int(usage.get("cacheWrite", 0) or 0)
                    if step_in or step_out or step_cr or step_cc:
                        usage_totals["inputTokens"] += step_in
                        usage_totals["outputTokens"] += step_out
                        usage_totals["cacheReadTokens"] += step_cr
                        usage_totals["cacheCreationTokens"] += step_cc
                        model_id = msg.get("model")
                        yield event("run.usage", usage={
                            **usage_totals,
                            "lastInputTokens": step_in,
                            "contextUsed": step_in + step_out + step_cr + step_cc,
                            **({"model": str(model_id).strip()} if isinstance(model_id, str) and model_id.strip() else {}),
                        })
                    if inp.record_usage:
                        inp.record_usage(usage)

            elif ftype == "agent_end":
                finished = True

        if finished:
            if last_kind:
                yield event("part.end", partIndex=parts[last_kind])
            yield event("message.end")
    finally:
        for task in (incoming, local, stopped, steering, revoked):
            task.cancel()
        await asyncio.gather(incoming, local, stopped, steering, revoked, return_exceptions=True)
        if not finished:
            with suppress(RpcError, OSError, TimeoutError):
                await client.command("abort", timeout=1.5)
