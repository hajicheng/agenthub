import asyncio
import json
import os
import signal
import subprocess
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from app.observability import redact_diagnostic
from app.services.env_policy import is_blocked_env_name
from app.services.workspace_utils import is_path_safe


class RpcError(RuntimeError):
    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class StdioClient:
    def __init__(self, process: asyncio.subprocess.Process | subprocess.Popen, env: dict[str, str] | None = None) -> None:
        self.process = process
        self.pending = {}
        self.notifications = asyncio.Queue(maxsize=512)
        self.requests = set()
        self.handler: Callable[[str, dict], Awaitable[dict]] | None = None
        self.sequence = 0
        self.writes = asyncio.Lock()
        self.closing = None
        self.file_changes = {}
        self.secrets = tuple(value for name, value in (env or {}).items() if value and is_blocked_env_name(name))
        self.runtime_secrets: tuple[str, ...] = ()
        self.stderr = deque(maxlen=30)
        self.stderr_reader = asyncio.create_task(self._read_stderr())
        self.reader = asyncio.create_task(self._read())

    @classmethod
    async def start(cls, command: list[str], cwd: str, env: dict[str, str]) -> "StdioClient":
        if not os.path.isdir(cwd) or not is_path_safe(os.path.realpath(cwd)):
            raise ValueError("Unsafe or missing provider working directory")
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
        if os.name == "nt" and isinstance(asyncio.get_running_loop(), asyncio.SelectorEventLoop):
            process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, **flags)
        else:
            spawning = asyncio.create_task(asyncio.create_subprocess_exec(
                *command, cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, limit=8 * 1024 * 1024, **flags))
            try:
                process = await asyncio.shield(spawning)
            except asyncio.CancelledError:
                await cls(await spawning, env).close()
                raise
        return cls(process, env)

    async def _read_stderr(self) -> None:
        try:
            while True:
                if isinstance(self.process, subprocess.Popen):
                    line = await asyncio.to_thread(self.process.stderr.readline, 8192)
                else:
                    line = await self.process.stderr.readline()
                if not line:
                    return
                self.stderr.append(redact_diagnostic(line.decode("utf-8", errors="replace").strip(),
                                                     (*self.secrets, *self.runtime_secrets)))
        except (OSError, ValueError):
            return

    def diagnostic(self, message: str, *, include_stderr: bool = False) -> str:
        if include_stderr and self.stderr:
            message += "\n" + "\n".join(self.stderr)
        return redact_diagnostic(message, (*self.secrets, *self.runtime_secrets))[:4000]

    async def send(self, frame: dict) -> None:
        data = json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n"
        async with self.writes:
            if isinstance(self.process, subprocess.Popen):
                await asyncio.to_thread(self.process.stdin.write, data)
                await asyncio.to_thread(self.process.stdin.flush)
            else:
                self.process.stdin.write(data)
                await self.process.stdin.drain()

    async def call(self, method: str, params: dict | None = None, timeout: float = 30) -> Any:
        if self.reader.done():
            raise RpcError(self.diagnostic(f"{method}: provider process disconnected", include_stderr=True))
        self.sequence += 1
        key = self.sequence
        future = asyncio.get_running_loop().create_future()
        self.pending[key] = future
        try:
            await self.send({"id": key, "method": method, "params": params or {}})
            return await asyncio.wait_for(future, timeout)
        except TimeoutError as exc:
            raise TimeoutError(f"等待外部 Agent 响应超时（{method}，{timeout:g} 秒）") from exc
        finally:
            self.pending.pop(key, None)

    async def _respond(self, frame: dict) -> None:
        try:
            if self.handler is None:
                raise ValueError("Unexpected runtime request")
            result = await self.handler(frame["method"], frame.get("params", {}))
            reply = {"result": result}
        except Exception:
            reply = {"error": {"code": -32603, "message": "Runtime request rejected"}}
        with suppress(BrokenPipeError, ConnectionResetError):
            await self.send({"id": frame["id"], **reply})

    def accept_notification(self, frame: dict) -> bool:
        return True

    def drain_notifications(self) -> list[dict | None]:
        frames = []
        while not self.notifications.empty():
            frames.append(self.notifications.get_nowait())
        return frames

    async def _read(self) -> None:
        failure = "Provider process disconnected"
        try:
            while True:
                if isinstance(self.process, subprocess.Popen):
                    line = await asyncio.to_thread(self.process.stdout.readline, 8 * 1024 * 1024)
                else:
                    line = await self.process.stdout.readline()
                if not line:
                    await asyncio.wait([self.stderr_reader], timeout=0.2)
                    break
                frame = json.loads(line)
                if not isinstance(frame, dict):
                    raise RpcError("Invalid provider RPC frame")
                if "method" in frame:
                    if "id" in frame:
                        task = asyncio.create_task(self._respond(frame))
                        self.requests.add(task)
                        task.add_done_callback(self.requests.discard)
                    else:
                        if frame["method"] == "item/started":
                            item = frame.get("params", {}).get("item", {})
                            if item.get("type") == "fileChange":
                                self.file_changes[item["id"]] = item.get("changes", [])
                        if self.accept_notification(frame):
                            await self.notifications.put(frame)
                elif (future := self.pending.get(frame.get("id"))) and not future.done():
                    if "error" in frame:
                        error = frame["error"]
                        future.set_exception(RpcError(self.diagnostic(str(error.get("message", "RPC error"))), error.get("code")))
                    else:
                        future.set_result(frame.get("result"))
        except (OSError, ValueError, RpcError) as exc:
            failure = f"Provider stream failed ({type(exc).__name__})"
        finally:
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(RpcError(self.diagnostic(failure, include_stderr=True)))
            if self.notifications.full():
                self.notifications.get_nowait()
            self.notifications.put_nowait(None)

    async def close(self) -> None:
        if self.closing is None:
            self.closing = asyncio.create_task(self._close())
        await asyncio.shield(self.closing)

    async def _close(self) -> None:
        for task in list(self.requests):
            task.cancel()
        self.reader.cancel()
        if os.name == "nt" and self.process.returncode is None:
            taskkill = os.path.join(os.environ["SystemRoot"], "System32", "taskkill.exe")
            with suppress(OSError, subprocess.TimeoutExpired):
                await asyncio.to_thread(subprocess.run, [taskkill, "/PID", str(self.process.pid), "/T", "/F"],
                                        capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=2)
        elif os.name != "nt":
            with suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGKILL)
        if self.process.returncode is None:
            with suppress(ProcessLookupError):
                self.process.kill()
        if isinstance(self.process, subprocess.Popen):
            await asyncio.to_thread(self.process.wait)
            self.process.stdout.close()
            self.process.stdin.close()
        else:
            await self.process.wait()
        await asyncio.gather(self.reader, *self.requests, return_exceptions=True)
        self.stderr_reader.cancel()
        await asyncio.gather(self.stderr_reader, return_exceptions=True)
        if isinstance(self.process, subprocess.Popen):
            self.process.stderr.close()
