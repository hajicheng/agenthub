from __future__ import annotations

import asyncio
import codecs
import os
import re
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from app.config import get_tool_logs_root
from app.runner.run_queue import publish
from app.services.env_policy import build_sandbox_env
from app.services.platform import IS_WINDOWS
from app.tools.types import ToolContext, ToolResult

MAX_LOG_BYTES = 5 * 1024 * 1024
MAX_TAIL_BYTES = 32 * 1024


def log_path(call_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", call_id):
        raise ValueError("Invalid tool log id")
    root = get_tool_logs_root().resolve()
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{call_id}.log"
    if path.is_symlink() or path.resolve().parent != root:
        raise ValueError("Invalid tool log path")
    return path


def read_log(call_id: str) -> dict:
    path = log_path(call_id)
    if not path.is_file():
        raise LookupError("Tool log not found")
    size = path.stat().st_size
    with path.open("rb") as handle:
        data = handle.read(MAX_LOG_BYTES)
    return {"callId": call_id, "content": data.decode("utf-8", errors="replace"),
            "truncated": size >= MAX_LOG_BYTES, "size": size}


@dataclass
class CommandScope:
    cancelled: threading.Event = field(default_factory=threading.Event)
    processes: dict[str, CommandProcess] = field(default_factory=dict)
    backgrounded_calls: dict[str, asyncio.Event] = field(default_factory=dict)
    stop_action: str | None = None
    external_processes: set = field(default_factory=set)

    def check(self) -> None:
        if self.cancelled.is_set():
            raise asyncio.CancelledError


class CommandScopes:
    def __init__(self) -> None:
        self.scopes: dict[str, CommandScope] = {}

    def get(self, run_id: str) -> CommandScope:
        return self.scopes.setdefault(run_id, CommandScope())

    def request_cancel(self, run_id: str, action: str = "abort") -> None:
        scope = self.get(run_id)
        scope.stop_action = action
        scope.cancelled.set()

    def release(self, run_id: str) -> None:
        self.scopes.pop(run_id, None)


command_scopes = CommandScopes()


class CommandProcess:
    def __init__(self, command: str, cwd: str, timeout: float, ctx: ToolContext, *,
                 extra_env: dict[str, str] | None = None) -> None:
        self.command, self.cwd, self.timeout, self.ctx = command, cwd, timeout, ctx
        self.extra_env = extra_env or {}
        self.call_id = ctx.call_id or uuid4().hex
        self.scope = command_scopes.get(ctx.run_id)
        self.path = log_path(self.call_id)
        self.process = None
        self.task: asyncio.Task | None = None
        self.readers: list[asyncio.Task] = []
        self.transferred = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.background_task_id: str | None = None
        self.started = time.monotonic()
        self.tails = {"stdout": "", "stderr": ""}
        self.pending = {"stdout": "", "stderr": ""}
        self.output_bytes = self.log_bytes = self.delta_count = 0
        self.tail_truncated = False
        self.killed = False
        self.result: ToolResult | None = None

    @property
    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)

    def append(self, stream: str, data: bytes) -> None:
        self.output_bytes += len(data)
        remaining = MAX_LOG_BYTES - self.log_bytes
        if remaining > 0:
            with self.path.open("ab") as handle:
                handle.write(data[:remaining])
            self.log_bytes += min(len(data), remaining)
        text = self.decoders[stream].decode(data)
        encoded = (self.tails[stream] + text).encode("utf-8")
        tail = encoded[-MAX_TAIL_BYTES:].decode("utf-8", errors="ignore")
        self.tail_truncated = self.tail_truncated or len(encoded) > MAX_TAIL_BYTES or len(tail.split("\n")) > 256
        self.tails[stream] = "\n".join(tail.split("\n")[-256:])
        self.pending[stream] = (self.pending[stream] + text)[-MAX_TAIL_BYTES:]

    def flush(self) -> None:
        for stream, chunk in self.pending.items():
            if chunk and not self.background_task_id and self.ctx.message_id:
                publish(self.ctx.conversation_id, "tool.output.delta", runId=self.ctx.run_id,
                        messageId=self.ctx.message_id, callId=self.call_id, stream=stream,
                        chunk=chunk, elapsedMs=self.elapsed_ms, truncated=self.tail_truncated)
                self.delta_count += 1
            self.pending[stream] = ""

    async def start(self) -> None:
        self.scope.check()
        self.path.write_bytes(b"")
        self.decoders = {stream: codecs.getincrementaldecoder("utf-8")("replace") for stream in self.tails}
        env = build_sandbox_env()
        if self.extra_env:
            env.update(self.extra_env)
        if IS_WINDOWS:
            self.process = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                 "$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); " + self.command],
                cwd=self.cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            loop = asyncio.get_running_loop()
            self.reader_done: list[asyncio.Event] = []
            for stream in self.tails:
                done = asyncio.Event()
                self.reader_done.append(done)
                def read_pipe(name=stream, pipe=getattr(self.process, stream), finished=done):
                    try:
                        while data := pipe.read1(4096):
                            consumed = threading.Event()
                            def consume(chunk=data, acknowledged=consumed):
                                try:
                                    self.append(name, chunk)
                                finally:
                                    acknowledged.set()
                            loop.call_soon_threadsafe(consume)
                            # Apply pipe backpressure rather than queueing unbounded output callbacks.
                            while not consumed.wait(0.1):
                                if loop.is_closed():
                                    return
                    finally:
                        pipe.close()
                        if not loop.is_closed():
                            loop.call_soon_threadsafe(finished.set)
                threading.Thread(target=read_pipe, daemon=True).start()
            self.readers = [asyncio.create_task(done.wait()) for done in self.reader_done]
        else:
            spawning = asyncio.create_task(asyncio.create_subprocess_shell(
                self.command, cwd=self.cwd, env=env, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, start_new_session=True,
            ))
            try:
                self.process = await asyncio.shield(spawning)
            except asyncio.CancelledError:
                self.process = await spawning
                self.cancelled.set()
            async def read_pipe(stream: str) -> None:
                while data := await getattr(self.process, stream).read(4096):
                    self.append(stream, data)
            self.readers = [asyncio.create_task(read_pipe(stream)) for stream in self.tails]
        self.scope.processes[self.call_id] = self
        self.scope.backgrounded_calls[self.call_id] = self.transferred
        self.task = asyncio.create_task(self._drive())

    def returncode(self) -> int | None:
        return self.process.poll() if IS_WINDOWS else self.process.returncode

    async def kill(self) -> None:
        if IS_WINDOWS:
            try:
                completed = await asyncio.to_thread(
                    subprocess.run, [str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"),
                                     "/PID", str(self.process.pid), "/T", "/F"],
                    capture_output=True, timeout=2, creationflags=subprocess.CREATE_NO_WINDOW,
                )
                self.killed = completed.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                pass
            if self.returncode() is None:
                self.process.kill()
        else:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.killed = True
            except ProcessLookupError:
                pass

    def metadata(self) -> dict:
        return {"exit_code": self.returncode(), "elapsed_ms": self.elapsed_ms,
                "output_bytes": self.output_bytes, "log_truncated": self.output_bytes > MAX_LOG_BYTES,
                "stream_delta_count": self.delta_count, "command_cancelled": self.cancelled.is_set() or (
                    not self.background_task_id and self.scope.cancelled.is_set()),
                "stop_action": self.scope.stop_action, "killed_process_tree": self.killed,
                "partial_output_preserved": bool(self.output_bytes), "background_task_id": self.background_task_id}

    async def _drive(self) -> ToolResult:
        status = "complete"
        execution_error = None
        try:
            while self.returncode() is None:
                if self.cancelled.is_set() or (not self.background_task_id and (
                    self.scope.cancelled.is_set() or self.ctx.abort_event.is_set()
                )):
                    status = "paused" if self.scope.stop_action == "pause" and not self.background_task_id else "aborted"
                    await self.kill()
                    break
                if time.monotonic() - self.started >= self.timeout:
                    status = "timed_out"
                    await self.kill()
                    break
                self.flush()
                await asyncio.sleep(0.1)
            # Reclaim descendants holding inherited pipes after the shell itself exits.
            if IS_WINDOWS:
                await asyncio.to_thread(self.process.wait, timeout=2)
            else:
                await self.kill()
                await self.process.wait()
            await asyncio.wait_for(asyncio.gather(*self.readers), timeout=2)
        except TimeoutError:
            await self.kill()
        except Exception as exc:
            status = "failed"
            execution_error = f"Command output collection failed: {type(exc).__name__}"
            await self.kill()
        finally:
            for reader in self.readers:
                if not reader.done():
                    reader.cancel()
            self.flush()
            value = {"exitCode": self.returncode(), **self.tails, "cwd": self.cwd, "elapsedMs": self.elapsed_ms,
                     "logId": self.call_id, "outputBytes": self.output_bytes,
                     "truncated": self.tail_truncated, "status": status}
            error = execution_error
            if status in ("aborted", "paused"):
                value.update(aborted=True, action=self.scope.stop_action or "abort")
                error = "运行已暂停" if status == "paused" else "已由用户中止"
            elif status == "timed_out":
                value["timedOut"] = True
                error = f"Command timed out after {int(self.timeout)}s"
            elif self.returncode() != 0:
                error = self.tails["stderr"].strip() or f"Exited with code {self.returncode()}"
            self.result = ToolResult(ok=error is None, value=value, error=error)
            self.scope.processes.pop(self.call_id, None)
            self.scope.backgrounded_calls.pop(self.call_id, None)
        return self.result

    async def foreground(self) -> ToolResult:
        transfer = asyncio.create_task(self.transferred.wait())
        try:
            await asyncio.wait([self.task, transfer], return_when=asyncio.FIRST_COMPLETED)
            if self.background_task_id:
                return ToolResult(True, {"backgrounded": True, "taskId": self.background_task_id,
                                         "elapsedMs": self.elapsed_ms, "logId": self.call_id, **self.tails})
            return self.task.result()
        except asyncio.CancelledError:
            if self.background_task_id:
                return ToolResult(True, {"backgrounded": True, "taskId": self.background_task_id, "logId": self.call_id})
            self.cancelled.set()
            return await asyncio.shield(self.task)
        finally:
            transfer.cancel()
