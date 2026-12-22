from __future__ import annotations

import asyncio
import json
import os
import secrets
import signal
import socket
import subprocess
import tempfile
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from app.adapters.multimodal import prepare_images
from app.adapters.external.rpc import RpcError
from app.adapters.runtime_context import with_current_time
from app.adapters.external.history import history_prompt
from app.adapters.types import AdapterInput
from app.runner.model_loop import assert_bot_access
from app.config import get_data_dir
from app.observability import redact_diagnostic
from app.services.env_policy import is_blocked_env_name
from app.services.workspace_utils import is_path_safe

if TYPE_CHECKING:
    from app.services.provider_instances import NewInstance

OPENCODE_USERNAME = "opencode"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        proc = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=3,
        )
        return f'"{pid}"'.encode("ascii") in (proc.stdout or b"")
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _kill_pid_tree(pid: int) -> None:
    if os.name == "nt":
        taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
        with suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run([taskkill, "/PID", str(pid), "/T", "/F"],
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=2)
    else:
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGKILL)


class OpenCodeServerLedger:
    def __init__(self, state_dir: Path | None = None) -> None:
        self.directory = (state_dir or (get_data_dir() / "providers")) / "opencode-servers"

    def track(self, pid: int, port: int, args: list[str]) -> Path:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        entry_path = self.directory / f"{pid}.json"
        payload = json.dumps({
            "version": 1, "pid": pid, "port": port, "args": args,
            "ownerPid": os.getpid(), "startedAt": int(time.time() * 1000),
        })
        with tempfile.NamedTemporaryFile("w", dir=self.directory, delete=False, encoding="utf-8") as tmp:
            tmp.write(payload)
            tmp_path = tmp.name
        os.replace(tmp_path, entry_path)
        return entry_path

    def forget(self, entry_path: Path | None) -> None:
        if entry_path:
            entry_path.unlink(missing_ok=True)

    def cleanup_orphans(self) -> int:
        if not self.directory.is_dir():
            return 0
        cleaned = 0
        for path in self.directory.glob("*.json"):
            try:
                entry = json.loads(path.read_text(encoding="utf-8"))
                owner_pid = int(entry.get("ownerPid", 0))
                pid = int(entry.get("pid", 0))
            except (OSError, ValueError, TypeError):
                path.unlink(missing_ok=True)
                continue
            if owner_pid and owner_pid != os.getpid() and not _pid_alive(owner_pid):
                if pid and _pid_alive(pid):
                    _kill_pid_tree(pid)
                path.unlink(missing_ok=True)
                cleaned += 1
        return cleaned


class _AliveFlag:
    def __init__(self, check: Callable[[], bool]) -> None:
        self._check = check

    def done(self) -> bool:
        return not self._check()


class OpenCodeClient:
    def __init__(
        self,
        base_url: str,
        *,
        password: str | None = None,
        api_prefix: str = "/api",
        version: str = "",
        process: asyncio.subprocess.Process | subprocess.Popen | None = None,
        env: dict[str, str] | None = None,
        ledger: OpenCodeServerLedger | None = None,
        ledger_entry: Path | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.password = password
        self.api_prefix = api_prefix
        self.version = version
        self.process = process
        self.ledger = ledger
        self.ledger_entry = ledger_entry
        self.file_changes: dict[str, list[dict]] = {}
        self.requests: set[asyncio.Task] = set()
        self.handler: Callable[[str, dict], Awaitable[dict]] | None = None
        self.secrets = tuple(v for k, v in (env or {}).items() if v and is_blocked_env_name(k))
        self.runtime_secrets: tuple[str, ...] = ()
        self.stderr: deque[str] = deque(maxlen=30)
        self._closed = False
        self.reader = _AliveFlag(self.is_alive)
        auth = httpx.BasicAuth(OPENCODE_USERNAME, password) if password else None
        self._owns_http = http_client is None
        self.http = http_client or httpx.AsyncClient(
            base_url=self.base_url, auth=auth, timeout=30.0, trust_env=False,
        )
        self.stderr_reader = asyncio.create_task(self._read_stderr()) if process and process.stderr else None

    def is_alive(self) -> bool:
        if self._closed:
            return False
        if self.process is not None and self.process.returncode is not None:
            return False
        return True

    async def _read_stderr(self) -> None:
        assert self.process and self.process.stderr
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

    @classmethod
    async def connect(
        cls,
        base_url: str,
        *,
        password: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> "OpenCodeClient":
        client = cls(base_url, password=password, http_client=http_client)
        try:
            await client.detect_api()
        except BaseException:
            await client.close()
            raise
        return client

    @classmethod
    async def start(
        cls,
        command: list[str],
        cwd: str,
        env: dict[str, str],
        *,
        launch_args: list[str] | None = None,
        ledger: OpenCodeServerLedger | None = None,
        startup_timeout: float = 20.0,
    ) -> "OpenCodeClient":
        if not os.path.isdir(cwd) or not is_path_safe(os.path.realpath(cwd)):
            raise ValueError("Unsafe or missing provider working directory")
        ledger = ledger or OpenCodeServerLedger()
        ledger.cleanup_orphans()
        port = _free_port()
        password = env.get("OPENCODE_SERVER_PASSWORD") or secrets.token_urlsafe(24)
        child_env = {**env, "OPENCODE_SERVER_PASSWORD": password}
        serve_args = ["serve", "--hostname", "127.0.0.1", "--port", str(port), *(launch_args or [])]
        argv = [*command, *serve_args]
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
        if os.name == "nt" and isinstance(asyncio.get_running_loop(), asyncio.SelectorEventLoop):
            process: asyncio.subprocess.Process | subprocess.Popen = subprocess.Popen(
                argv, cwd=cwd, env=child_env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **flags,
            )
        else:
            process = await asyncio.create_subprocess_exec(
                *argv, cwd=cwd, env=child_env, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE, **flags,
            )
        entry = ledger.track(process.pid, port, serve_args)
        client = cls(
            f"http://127.0.0.1:{port}", password=password, process=process,
            env=child_env, ledger=ledger, ledger_entry=entry,
        )
        deadline = time.monotonic() + startup_timeout
        try:
            while time.monotonic() < deadline:
                if process.returncode is not None:
                    raise RpcError(client.diagnostic("OpenCode server exited before becoming healthy", include_stderr=True))
                try:
                    await client.detect_api()
                    return client
                except (httpx.HTTPError, RpcError):
                    await asyncio.sleep(0.15)
            raise RpcError(client.diagnostic("Timed out waiting for OpenCode server health", include_stderr=True))
        except BaseException:
            await client.close()
            raise

    async def detect_api(self) -> dict[str, Any]:
        for prefix in ("/api", ""):
            try:
                resp = await self.http.get(f"{prefix}/global/health", timeout=5.0)
            except httpx.HTTPError:
                continue
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and data.get("healthy") is True:
                    self.api_prefix = prefix
                    self.version = str(data.get("version") or "")
                    return data
        raise RpcError("OpenCode server did not return a valid health response")

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        url = f"{self.api_prefix}{path}"
        resp = await self.http.request(method, url, **kwargs)
        if resp.status_code == 404 and self.api_prefix == "/api":
            fallback = await self.http.request(method, path, **kwargs)
            if fallback.status_code < 400:
                self.api_prefix = ""
                resp = fallback
        if resp.status_code >= 400:
            raise RpcError(self.diagnostic(f"OpenCode {method} {path} failed ({resp.status_code}): {resp.text[:400]}"))
        if not resp.content:
            return None
        return resp.json()

    async def list_providers(self, cwd: str | None = None) -> dict[str, Any]:
        data = await self._request("GET", "/provider", params={"directory": cwd} if cwd else None)
        return data if isinstance(data, dict) else {"all": [], "connected": []}

    async def list_commands(self) -> list[dict[str, Any]]:
        try:
            data = await self._request("GET", "/command")
            return data if isinstance(data, list) else (data.get("data", []) if isinstance(data, dict) else [])
        except (RpcError, httpx.HTTPError):
            return []

    async def usage_limits(self, cwd: str | None = None) -> dict[str, Any] | None:
        params = {"directory": cwd} if cwd else None
        for path in ("/usage", "/provider/usage"):
            try:
                data = await self._request("GET", path, params=params)
                if isinstance(data, dict):
                    return data
            except (RpcError, httpx.HTTPError):
                continue
        return None

    async def register_mcp(self, name: str, url: str, token: str) -> None:
        payload = {
            "name": name,
            "config": {"type": "remote", "url": url, "headers": {"Authorization": f"Bearer {token}"}},
        }
        with suppress(RpcError, httpx.HTTPError):
            await self._request("POST", "/mcp", json=payload)

    async def create_session(self, cwd: str) -> str:
        data = await self._request("POST", "/session", json={"directory": cwd}, params={"directory": cwd})
        payload = data.get("data", data) if isinstance(data, dict) else {}
        session_id = payload.get("id") or payload.get("sessionID")
        if not session_id:
            raise RpcError("OpenCode session/create returned no session id")
        return str(session_id)

    async def get_session(self, session_id: str, cwd: str) -> dict[str, Any]:
        data = await self._request("GET", f"/session/{session_id}", params={"directory": cwd})
        return data.get("data", data) if isinstance(data, dict) else {}

    async def fork_session(self, session_id: str, message_id: str | None = None) -> str:
        body = {"messageID": message_id} if message_id else {}
        data = await self._request("POST", f"/session/{session_id}/fork", json=body)
        payload = data.get("data", data) if isinstance(data, dict) else {}
        forked = payload.get("id") or payload.get("sessionID")
        if not forked:
            raise RpcError("OpenCode fork returned no session id")
        return str(forked)

    async def summarize_session(self, session_id: str) -> None:
        await self._request("POST", f"/session/{session_id}/summarize", json={})

    async def abort_session(self, session_id: str) -> None:
        await self._request("POST", f"/session/{session_id}/abort", json={}, timeout=3.0)

    async def prompt_async(
        self,
        session_id: str,
        parts: list[dict[str, Any]],
        *,
        model: dict[str, str] | None = None,
        system: str | None = None,
        cwd: str | None = None,
        variant: str | None = None,
    ) -> None:
        body: dict[str, Any] = {"parts": parts}
        if model:
            body["model"] = model
        if system:
            body["system"] = system
        if variant:
            body["variant"] = variant
        params = {"directory": cwd} if cwd else None
        await self._request("POST", f"/session/{session_id}/prompt_async", json=body, params=params)

    async def reply_permission(self, permission_id: str, reply: str) -> None:
        await self._request("POST", f"/permission/{permission_id}/reply", json={"reply": reply})

    async def reply_question(self, question_id: str, answers: list[list[str]]) -> None:
        await self._request("POST", f"/question/{question_id}/reply", json={"answers": answers})

    async def events(
        self,
        cwd: str | None = None,
        *,
        on_connected: Callable[[], None] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        params = {"directory": cwd} if cwd else None
        url = f"{self.api_prefix}/event"
        async with self.http.stream("GET", url, params=params, headers={"Accept": "text/event-stream"}, timeout=None) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", errors="replace")
                raise RpcError(self.diagnostic(f"OpenCode SSE stream failed ({resp.status_code}): {body[:400]}"))
            if on_connected:
                on_connected()
            data_lines: list[str] = []
            async for line in resp.aiter_lines():
                if line.startswith("data:"):
                    data_lines.append(line[5:].strip())
                elif line == "" and data_lines:
                    raw = "\n".join(data_lines)
                    data_lines.clear()
                    with suppress(json.JSONDecodeError):
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict):
                            yield parsed
            if data_lines:
                with suppress(json.JSONDecodeError):
                    parsed = json.loads("\n".join(data_lines))
                    if isinstance(parsed, dict):
                        yield parsed

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for task in list(self.requests):
            task.cancel()
        if self._owns_http:
            with suppress(Exception):
                await self.http.aclose()
        if self.process is not None:
            if self.process.returncode is None:
                _kill_pid_tree(self.process.pid)
                with suppress(ProcessLookupError, OSError):
                    self.process.kill()
            if isinstance(self.process, subprocess.Popen):
                with suppress(Exception):
                    await asyncio.to_thread(self.process.wait, 2)
                if self.process.stderr:
                    with suppress(OSError):
                        self.process.stderr.close()
            else:
                with suppress(Exception):
                    await asyncio.wait_for(self.process.wait(), timeout=2)
        if self.stderr_reader:
            self.stderr_reader.cancel()
            await asyncio.gather(self.stderr_reader, return_exceptions=True)
        if self.ledger:
            self.ledger.forget(self.ledger_entry)


def _split_opencode_model(model_id: str | None) -> dict[str, str] | None:
    if not model_id or "/" not in model_id:
        return None
    provider_id, model = model_id.split("/", 1)
    if not provider_id or not model:
        return None
    return {"providerID": provider_id, "modelID": model}


def _opencode_models(catalog: dict) -> list[dict]:
    connected = set(catalog.get("connected") or [])
    models = []
    for provider in catalog.get("all") or catalog.get("providers") or []:
        if not isinstance(provider, dict):
            continue
        provider_id = provider.get("id") or ""
        if connected and provider_id not in connected:
            continue
        entries = provider.get("models") or {}
        for model in entries.values() if isinstance(entries, dict) else entries:
            if not isinstance(model, dict) or not (model_id := model.get("id")):
                continue
            full_id = f"{provider_id}/{model_id}" if provider_id else model_id
            variants = model.get("variants") or {}
            levels = []
            if isinstance(variants, dict):
                levels = [key for key, config in variants.items()
                          if isinstance(key, str) and not (isinstance(config, dict) and config.get("disabled"))]
            elif isinstance(variants, list):
                levels = [item["id"] for item in variants
                          if isinstance(item, dict) and isinstance(item.get("id"), str) and not item.get("disabled")]
            capabilities = model.get("capabilities") or {}
            reasoning = capabilities.get("reasoning", model.get("reasoning"))
            controls = reasoning.get("effort") if isinstance(reasoning, dict) and reasoning.get("supported") else None
            controls = controls or model.get("reasoningEffort")
            if not levels and isinstance(controls, list):
                levels = [value for value in controls if isinstance(value, str) and value != "default"]
            limit = model.get("limit") or {}
            models.append({
                "id": full_id, "name": model.get("name") or full_id,
                "contextWindow": limit.get("context") if isinstance(limit, dict) else None,
                "supportsReasoning": bool(levels or (reasoning.get("supported") if isinstance(reasoning, dict) else reasoning)),
                **({"effortLevels": levels} if levels else {}),
            })
    return models


class OpenCodeDriver:
    kind = "opencode"

    async def open(self, instance: "NewInstance", cwd: str, env: dict[str, str]) -> OpenCodeClient:
        from app.adapters.external.drivers import launcher

        if instance.config.apiBaseUrl:
            return await OpenCodeClient.connect(instance.config.apiBaseUrl, password=instance.apiKey)
        command = launcher(instance.config.binaryPath or "opencode")
        return await OpenCodeClient.start(command, cwd, env, launch_args=instance.config.launchArgs)

    async def probe(self, client: OpenCodeClient, cwd: str, instance: "NewInstance") -> dict:
        from app.adapters.external.drivers import executable

        providers = await client.list_providers(cwd)
        commands = await client.list_commands()
        models = _opencode_models(providers)
        connected = providers.get("connected")
        authenticated = bool(connected or models or instance.apiKey)
        return {
            "binaryPath": None if instance.config.apiBaseUrl else executable(instance.config.binaryPath or "opencode"),
            "installedVersion": client.version or None,
            "auth": {
                "authenticated": authenticated,
                "authMethods": [{"id": "cli_login", "label": "OpenCode login", "kind": "cli_login"}],
            },
            "models": models,
            "slashCommands": [{"name": str(c["name"]), "description": c.get("description")}
                              for c in commands if isinstance(c, dict) and c.get("name")],
        }


def _map_opencode_permission(props: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    perm = str(props.get("permission") or props.get("type") or "").lower()
    patterns = props.get("patterns") or []
    metadata = props.get("metadata") or {}
    if perm in ("bash", "shell", "command", "exec"):
        cmd = metadata.get("command") or (patterns[0] if patterns else "")
        return "Bash", {"command": str(cmd)}
    if perm in ("write", "create"):
        path = metadata.get("filePath") or metadata.get("path") or (patterns[0] if patterns else "")
        return "Write", {"file_path": str(path), "content": metadata.get("content", "")}
    if perm in ("edit", "patch", "multiedit"):
        path = metadata.get("filePath") or metadata.get("path") or (patterns[0] if patterns else "")
        return "Edit", {"file_path": str(path)}
    return "Bash", {"command": f"{perm} {' '.join(str(p) for p in patterns)}".strip()}


async def stream_opencode(inp: AdapterInput, abort: asyncio.Event, event: Callable[..., dict]) -> AsyncIterator[dict]:
    session = inp.external_session
    client: OpenCodeClient = session.client
    if abort.is_set():
        return

    if inp.mcp_url and inp.mcp_server:
        await client.register_mcp("agenthub", inp.mcp_url, inp.mcp_server.token)

    thread = session.native_thread
    resumed = False
    if thread:
        try:
            await client.get_session(thread, inp.workspace_path)
            resumed = True
        except (RpcError, httpx.HTTPError):
            thread = None
    if not thread:
        thread = await client.create_session(inp.workspace_path)

    yield event("message.start", agentId=inp.agent_id)
    yield event("provider.session.bound", providerInstanceId=session.instance_id,
                driverKind=session.instance.driverKind, nativeThreadId=thread, agentId=inp.agent_id)

    prompt = await history_prompt(inp, resumed)
    prompt, images = prepare_images(prompt, inp.attachments, inp.supports_vision)
    prompt_parts = [{"type": "text", "text": prompt}]
    prompt_parts.extend({"type": "file", "mime": a.mime_type, "url": f"data:{a.mime_type};base64,{data}"}
                        for a, data in images)

    model = _split_opencode_model(inp.model_id)
    variant = None
    if model and (effort := inp.provider_options.get("reasoningEffort") or inp.provider_options.get("variant")):
        with suppress(RpcError, httpx.HTTPError, TimeoutError):
            catalog = await client.list_providers(inp.workspace_path)
            if any(entry["id"] == inp.model_id and effort in entry.get("effortLevels", [])
                   for entry in _opencode_models(catalog)):
                variant = effort

    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=512)
    sse_ready = asyncio.Event()
    sse_error: list[str] = []

    async def consume_sse() -> None:
        try:
            async for frame in client.events(inp.workspace_path, on_connected=sse_ready.set):
                await queue.put(frame)
        except Exception as exc:
            sse_error.append(str(exc))
            await queue.put({"type": "__sse_error__", "error": str(exc)})
        finally:
            sse_ready.set()
            await queue.put(None)

    sse_task = asyncio.create_task(consume_sse())
    await asyncio.wait_for(sse_ready.wait(), timeout=10.0)
    if sse_error:
        sse_task.cancel()
        await asyncio.gather(sse_task, return_exceptions=True)
        raise RpcError(client.diagnostic(f"OpenCode SSE connection failed: {sse_error[0]}", include_stderr=True))
    try:
        assert_bot_access(inp)
    except BaseException:
        sse_task.cancel()
        await asyncio.gather(sse_task, return_exceptions=True)
        raise
    await client.prompt_async(
        thread,
        prompt_parts,
        model=model,
        variant=variant,
        system=with_current_time(inp.system_prompt),
        cwd=inp.workspace_path,
    )

    parts: dict[str, int] = {}
    part_lengths: dict[str, int] = {}
    seen_tools: set[str] = set()
    completed_tools: set[str] = set()
    usage_totals = {"inputTokens": 0, "outputTokens": 0, "cacheReadTokens": 0, "cacheCreationTokens": 0}
    seen_steps: set[str] = set()

    incoming = asyncio.create_task(queue.get())
    local = asyncio.create_task(inp.provider_events.get())
    stopped = asyncio.create_task(abort.wait())
    finished = False
    try:
        while not finished:
            done, _ = await asyncio.wait([incoming, local, stopped], return_when=asyncio.FIRST_COMPLETED)
            if stopped in done:
                break
            if local in done:
                kind, fields = local.result()
                yield event(kind, **fields)
                local = asyncio.create_task(inp.provider_events.get())
            if incoming not in done:
                continue
            frame = incoming.result()
            incoming = asyncio.create_task(queue.get())
            if frame is None:
                raise RpcError(client.diagnostic("OpenCode event stream ended before turn completion", include_stderr=True))
            etype = str(frame.get("type") or "")
            if etype == "__sse_error__":
                raise RpcError(client.diagnostic(f"OpenCode SSE error: {frame.get('error')}", include_stderr=True))
            props = frame.get("properties") or frame.get("data") or {}
            if not isinstance(props, dict):
                continue
            ev_session = props.get("sessionID") or (props.get("part") or {}).get("sessionID") or (props.get("info") or {}).get("sessionID")
            if ev_session and ev_session != thread:
                continue

            if etype == "message.part.delta":
                pid = str(props.get("partID") or props.get("id") or "text")
                field = str(props.get("field") or "text")
                delta_text = str(props.get("delta") or "")
                kind = "thinking" if field == "reasoning" else "text"
                if delta_text:
                    if pid not in parts:
                        parts[pid] = len(parts)
                        yield event("part.start", partIndex=parts[pid], part={"type": kind, "content": ""})
                    part_lengths[pid] = part_lengths.get(pid, 0) + len(delta_text)
                    yield event("part.delta", partIndex=parts[pid], delta={"type": f"{kind}.append", "text": delta_text})

            elif etype == "message.part.updated":
                part = props.get("part") or props
                ptype = str(part.get("type") or "")
                pid = str(part.get("id") or "")
                if ptype in ("text", "reasoning"):
                    kind = "thinking" if ptype == "reasoning" else "text"
                    full_text = str(part.get("text") or "")
                    prev_len = part_lengths.get(pid, 0)
                    delta_text = str(props.get("delta") or (full_text[prev_len:] if len(full_text) > prev_len else ""))
                    if delta_text:
                        if pid not in parts:
                            parts[pid] = len(parts)
                            yield event("part.start", partIndex=parts[pid], part={"type": kind, "content": ""})
                        part_lengths[pid] = max(len(full_text), prev_len + len(delta_text))
                        yield event("part.delta", partIndex=parts[pid], delta={"type": f"{kind}.append", "text": delta_text})
                elif ptype == "tool":
                    call_id = str(part.get("callID") or pid)
                    tool_name = str(part.get("tool") or "tool")
                    state = part.get("state") or {}
                    status = str(state.get("status") or "")
                    args = state.get("input") if isinstance(state.get("input"), dict) else {}
                    if call_id not in seen_tools:
                        seen_tools.add(call_id)
                        yield event("tool.call", callId=call_id, toolName=tool_name, args=args)
                    if tool_name in ("task", "subagent"):
                        sub_status = {"pending": "running", "running": "running", "completed": "completed", "error": "failed"}.get(status, "running")
                        yield event("provider.subagent.updated", subagentId=call_id,
                                    title=str(args.get("description") or args.get("prompt") or tool_name),
                                    status=sub_status, summary=state.get("output") if isinstance(state.get("output"), str) else None)
                    if status in ("completed", "error") and call_id not in completed_tools:
                        completed_tools.add(call_id)
                        result = state.get("error") if status == "error" else state.get("output")
                        yield event("tool.result", callId=call_id, result=result, isError=status == "error")
                elif ptype == "step-finish" and pid and pid not in seen_steps:
                    seen_steps.add(pid)
                    tokens = part.get("tokens") or {}
                    cache = tokens.get("cache") or {}
                    step_in = int(tokens.get("input", 0) or 0)
                    step_out = int(tokens.get("output", 0) or 0)
                    step_cr = int(cache.get("read", 0) or 0)
                    step_cc = int(cache.get("write", 0) or 0)
                    if step_in or step_out or step_cr or step_cc:
                        usage_totals["inputTokens"] += step_in
                        usage_totals["outputTokens"] += step_out
                        usage_totals["cacheReadTokens"] += step_cr
                        usage_totals["cacheCreationTokens"] += step_cc
                        model_id = part.get("modelID") or (props.get("info") or {}).get("modelID")
                        yield event("run.usage", usage={
                            **usage_totals,
                            "lastInputTokens": step_in,
                            "contextUsed": step_in + step_out + step_cr + step_cc,
                            **({"model": str(model_id).strip()} if isinstance(model_id, str) and model_id.strip() else {}),
                        })

            elif etype in ("todo.updated", "session.todo"):
                todos = props.get("todos") or []
                yield event("provider.plan.updated", steps=[
                    {"id": str(i), "title": str(t.get("content") or t.get("text") or ""),
                     "status": str(t.get("status") or "pending")}
                    for i, t in enumerate(todos) if isinstance(t, dict)
                ])

            elif etype == "permission.asked":
                perm_id = str(props.get("id") or "")
                if perm_id and client.handler:
                    mapped_name, mapped_args = _map_opencode_permission(props)

                    async def _handle_permission(pid: str = perm_id, mname: str = mapped_name, margs: dict = mapped_args) -> None:
                        try:
                            decision = await client.handler(
                                "runtime.approvalRequest", {"name": mname, "args": margs, "allow_edits": False},
                            )
                            reply = "once" if decision.get("behavior") == "allow" else "reject"
                        except Exception:
                            reply = "reject"
                        with suppress(RpcError, httpx.HTTPError, OSError):
                            await client.reply_permission(pid, reply)

                    req_task = asyncio.create_task(_handle_permission())
                    client.requests.add(req_task)
                    req_task.add_done_callback(client.requests.discard)

            elif etype == "question.asked":
                q_id = str(props.get("id") or "")
                raw_questions = props.get("questions") or []
                if q_id and client.handler and isinstance(raw_questions, list):
                    questions = [{
                        "header": str(q.get("header") or "OpenCode"),
                        "question": str(q.get("question") or ""),
                        "options": [{"label": str(o.get("label") or o)} if isinstance(o, dict) else {"label": str(o)}
                                    for o in (q.get("options") or [{"label": "其他"}, {"label": "Skip"}])],
                    } for q in raw_questions if isinstance(q, dict)]

                    async def _handle_question(qid: str = q_id, qs: list[dict] = questions) -> None:
                        try:
                            resp = await client.handler("runtime.userQuestion", {"questions": qs})
                            answers_map = resp.get("answers") or {}
                            ordered = [[str(answers_map.get(q["question"], ""))] for q in qs]
                        except Exception:
                            ordered = [[""] for _ in qs]
                        with suppress(RpcError, httpx.HTTPError, OSError):
                            await client.reply_question(qid, ordered)

                    req_task = asyncio.create_task(_handle_question())
                    client.requests.add(req_task)
                    req_task.add_done_callback(client.requests.discard)

            elif etype in ("session.idle", "session.execution.succeeded"):
                finished = True

            elif etype in ("session.error", "session.execution.failed", "session.execution.interrupted"):
                err = props.get("error") or props.get("message") or etype
                if isinstance(err, dict):
                    err = err.get("message") or err.get("name") or str(err)
                raise RpcError(client.diagnostic(f"OpenCode turn failed: {err}", include_stderr=True))

        if finished:
            for index in parts.values():
                yield event("part.end", partIndex=index)
            yield event("message.end")
    finally:
        pending_reqs = list(client.requests)
        for task in (incoming, local, stopped, sse_task, *pending_reqs):
            task.cancel()
        await asyncio.gather(incoming, local, stopped, sse_task, *pending_reqs, return_exceptions=True)
        if not finished:
            with suppress(RpcError, httpx.HTTPError, TimeoutError):
                await client.abort_session(thread)
