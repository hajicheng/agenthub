from __future__ import annotations

import asyncio
import os
import shlex
from contextlib import asynccontextmanager
from dataclasses import replace
from uuid import uuid4

from app.sandbox.local import LocalSandbox
from app.services.acp_forms import answer_form
from app.services.fs_service import get_workspace_for_conversation, workspace_for_worktree
from app.services.provider_mcp import AgentHubLocalMcpServer
from app.services.workspace_utils import assert_path_within_workspace, get_effective_cwd
from app.tools.command_scope import CommandProcess, MAX_TAIL_BYTES
from app.tools.types import ToolResult

SESSION_OPTIONAL = {"elicitation/create", "terminal/output", "terminal/wait_for_exit", "terminal/kill", "terminal/release"}


def render_command(executable: str, arguments: list[str]) -> str:
    parts = [executable, *arguments]
    if not executable or any(not isinstance(part, str) or "\0" in part or "\n" in part or "\r" in part for part in parts):
        raise ValueError("Invalid ACP terminal command")
    if os.name == "nt":
        return "& " + " ".join("'" + part.replace("'", "''") + "'" for part in parts)
    return shlex.join(parts)


class AcpCallbacks:
    def __init__(self, mcp: AgentHubLocalMcpServer, vendor: str = "") -> None:
        self.mcp = mcp
        self.vendor = vendor
        self.terminals: dict[str, tuple[CommandProcess, int]] = {}
        self.session_id: str | None = None
        self.approved_writes: set[tuple[str, str]] = set()
        self.approved_commands: set[str] = set()

    @asynccontextmanager
    async def bind(self, client):
        client.handler = self
        try:
            yield self
        finally:
            client.handler = None
            await asyncio.gather(*(self.release(p) for p, _ in self.terminals.values()), return_exceptions=True)
            self.terminals.clear()

    async def release(self, process: CommandProcess) -> None:
        if process.returncode() is None:
            process.cancelled.set()
        if process.task is not None:
            await asyncio.shield(process.task)

    async def authorize(self, name: str, args: dict) -> dict | ToolResult:
        return await self.mcp.authorize(name, args, uuid4().hex, allow_edits=False)

    async def __call__(self, method: str, params: dict) -> dict:
        session = params.get("sessionId")
        scoped = session == self.session_id if "sessionId" in params else method in SESSION_OPTIONAL
        if self.mcp.ctx.abort_event.is_set() or not scoped or not self.session_id:
            raise ValueError("ACP callback is outside the active session")
        ctx = self.mcp.ctx
        workspace = get_workspace_for_conversation(ctx.conversation_id)
        if not workspace:
            raise ValueError("ACP workspace unavailable")
        if method in ("elicitation/create", "session/request_input", "_session/request_input"):
            return await self.elicitation(params)
        workspace = workspace_for_worktree(workspace, ctx.conversation_id, ctx.run_id, cwd=ctx.workspace_path)
        if method == "session/request_permission":
            return await self.permission(workspace, params)
        if method == "fs/read_text_file":
            line, limit = params.get("line"), params.get("limit")
            if line is not None and (not isinstance(line, int) or line < 1):
                raise ValueError("Invalid ACP line")
            if limit is not None and (not isinstance(limit, int) or limit < 1):
                raise ValueError("Invalid ACP line limit")
            return {"content": LocalSandbox(workspace).read_file(params["path"], start_line=line,
                    end_line=(line or 1) + limit - 1 if limit else None)["content"]}
        if method == "fs/write_text_file":
            path = assert_path_within_workspace(workspace, params["path"])
            args = {"path": path, "content": params["content"]}
            fingerprint = (path, args["content"])
            if fingerprint in self.approved_writes:
                self.approved_writes.remove(fingerprint)
            elif not isinstance(await self.authorize("fs_write", args), dict):
                raise PermissionError("ACP file write rejected")
            LocalSandbox(workspace).write_file(path, args["content"])
            return {}
        if method == "terminal/create":
            if len(self.terminals) >= 16:
                raise ValueError("Too many active ACP terminals")
            cwd = assert_path_within_workspace(workspace, params.get("cwd") or get_effective_cwd(workspace))
            command = render_command(params["command"], params.get("args") or [])
            if params.get("env"):
                raise ValueError("ACP terminals use AgentHub's scrubbed environment")
            if cwd == get_effective_cwd(workspace) and command in self.approved_commands:
                self.approved_commands.remove(command)
            elif not isinstance(await self.authorize("bash", {"command": command, "cwd": cwd}), dict):
                raise PermissionError("ACP terminal command rejected")
            if cwd != assert_path_within_workspace(workspace, cwd) or len(self.terminals) >= 16:
                raise ValueError("ACP terminal working directory changed or limit reached")
            identifier = uuid4().hex
            process = CommandProcess(command, cwd, 3600, replace(self.mcp.ctx, call_id=identifier))
            await process.start()
            self.terminals[identifier] = (process, max(1, min(params.get("outputByteLimit") or MAX_TAIL_BYTES, MAX_TAIL_BYTES)))
            return {"terminalId": identifier}
        if not method.startswith("terminal/"):
            raise ValueError(f"Unsupported ACP callback: {method}")
        identifier = params["terminalId"]
        terminal = self.terminals.get(identifier)
        if terminal is None:
            raise ValueError("ACP terminal is outside the active session")
        process, limit = terminal
        if method == "terminal/output":
            output = (process.tails["stdout"] + process.tails["stderr"]).encode()
            status = {"exitCode": process.returncode()} if process.returncode() is not None else None
            return {"output": output[-limit:].decode(errors="ignore"),
                    "truncated": process.tail_truncated or process.output_bytes > limit, "exitStatus": status}
        if method == "terminal/wait_for_exit":
            await asyncio.shield(process.task)
            return {"exitCode": process.returncode()}
        if method in ("terminal/kill", "terminal/release"):
            await self.release(process)
            if method.endswith("/release"):
                self.terminals.pop(identifier, None)
            return {}
        raise ValueError("Unknown ACP terminal method")

    async def permission(self, workspace: dict, params: dict) -> dict:
        call = params["toolCall"]
        actions = [option for option in params["options"] if option.get("optionId") != "plan_bypass"]
        kind = call.get("kind")
        raw = call.get("rawInput") or {}
        raw = raw if isinstance(raw, dict) else {}
        approved = False
        if kind in ("read", "search", "edit", "delete", "move"):
            for loc in call.get("locations") or []:
                assert_path_within_workspace(workspace, loc["path"])
        if kind in ("read", "search"):
            approved = True
        elif kind in ("edit", "delete", "move"):
            location = next(iter(call.get("locations") or []), {})
            path = raw.get("path") or raw.get("file_path") or location.get("path")
            if isinstance(path, str) and isinstance(raw.get("content"), str):
                path = assert_path_within_workspace(workspace, path)
                approved = isinstance(await self.authorize("fs_write", {"path": path, "content": raw["content"]}), dict)
                if approved:
                    self.approved_writes.add((path, raw["content"]))
            elif path:
                assert_path_within_workspace(workspace, path)
                approved = isinstance(await self.authorize("fs_edit", {"path": path}), dict)
        elif kind == "execute" and isinstance(raw.get("command"), str):
            command = render_command(raw["command"], raw["args"]) if isinstance(raw.get("args"), list) else raw["command"]
            approved = isinstance(await self.authorize("bash", {"command": command}), dict)
            if approved:
                self.approved_commands.add(command)
        elif kind in (None, "other"):
            name = call.get("name")
            meta = call.get("_meta")
            mcp = meta.get("mcp") if isinstance(meta, dict) else None
            if isinstance(mcp, dict):
                name = mcp.get("toolName") or name
                approved = (mcp.get("serverName") == "agenthub" and isinstance(name, str)
                            and name.removeprefix("mcp__agenthub__") in self.mcp.tools)
            elif isinstance(name, str) and name.startswith("mcp__agenthub__"):
                approved = name.removeprefix("mcp__agenthub__") in self.mcp.tools
        preferred = ("allow_once",) if approved else ("reject_once", "reject_always")
        option = next((opt for opt in actions if opt.get("kind") in preferred), None)
        return {"outcome": {"outcome": "selected", "optionId": option["optionId"]} if option else {"outcome": "cancelled"}}

    async def elicitation(self, params: dict) -> dict:
        from app.services.provider_requests import RuntimeRequests

        if "questions" in params:
            questions = params["questions"]
            answer = await RuntimeRequests(self.mcp, {}).questions(questions)
            return {"answers": answer}
        try:
            return await answer_form(self.vendor, params, RuntimeRequests(self.mcp, {}).questions)
        except ValueError:
            return {"action": "cancel"}
