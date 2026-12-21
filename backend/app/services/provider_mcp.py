import asyncio
import json
import os
import secrets
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, nullcontext
from dataclasses import replace
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from app.db.client import db_read, db_tx
from app.observability import trace_step
from app.runner.durable_runtime import DurableRuntime, RunSuspended
from app.runner.run_queue import publish
from app.services.agent_output_service import protect_mcp_token
from app.services.artifact_service import get_artifact
from app.services.hitl_approval import authorize_tool
from app.adapters.multimodal import encode_image, load_attachments
from app.tools.registry import tool_registry
from app.tools.types import OUTPUT_TOOL_NAMES, TASK_TOOL_NAMES, ToolContext, ToolResult

TOOLS = ["search_chat_history", "read_attachment", *OUTPUT_TOOL_NAMES, *TASK_TOOL_NAMES, "send_to_agent", "submit_output", "write_artifact", "read_artifact", "deploy_artifact", "deploy_workspace", "ask_user"]


class AgentHubLocalMcpServer:
    def __init__(self, ctx: ToolContext, runtime: DurableRuntime | None,
                 emit: Callable[..., None], workspace_mode: str = "sandbox", *, has_output_schema: bool = False, allow_chat_history: bool = False) -> None:
        self.ctx = ctx
        self.runtime = runtime
        self.emit = emit
        self.allow_shell = workspace_mode == "local" or os.name != "nt"
        self.token = secrets.token_urlsafe(32)
        self.tools = {tool.name: tool for tool in tool_registry.resolve(TOOLS, can_delegate=ctx.delegate_task is not None)}
        if not allow_chat_history:
            self.tools.pop("search_chat_history", None)
        if not has_output_schema:
            self.tools.pop("submit_output", None)
        self.lock = asyncio.Lock()

    async def authorize(self, name: str, args: dict, step: str, *, allow_edits: bool = True) -> dict | ToolResult:
        ctx = replace(self.ctx, allow_approval_edits=allow_edits)
        async with self.lock:
            try:
                return await authorize_tool(name, args, ctx, self.runtime, step, "External provider request")
            except RunSuspended:
                while not self.ctx.abort_event.is_set():
                    with db_read() as db:
                        row = db.execute("SELECT status FROM run_signals WHERE run_id=? AND step_id=?",
                                         (self.ctx.run_id, step)).fetchone()
                    if row and row[0] != "pending":
                        result = await authorize_tool(name, args, ctx, self.runtime, step, "External provider request")
                        with db_tx() as db:
                            resumed = db.execute("""UPDATE agent_runs SET state='running', waiting_signal_key=NULL
                                       WHERE id=? AND state='waiting_signal'""", (self.ctx.run_id,)).rowcount
                        if not resumed or self.ctx.abort_event.is_set():
                            raise asyncio.CancelledError
                        publish(self.ctx.conversation_id, "run.state", runId=self.ctx.run_id, state="running")
                        return result
                    await asyncio.sleep(0.1)
                raise asyncio.CancelledError

    async def call(self, name: str, args: dict) -> dict:
        if self.ctx.abort_event.is_set() or name not in self.tools:
            raise ValueError("Tool unavailable for this run")
        step = uuid4().hex
        with trace_step(
            "provider.mcp.call",
            as_type="tool",
            conversation_id=self.ctx.conversation_id,
            metadata={"tool_name": name, "agent_id": self.ctx.agent_id, "run_id": self.ctx.run_id},
            input=args,
            secrets=(self.token,),
            abort_event=self.ctx.abort_event,
        ) as obs:
            checked = await self.authorize(name, args, step)
            result = checked if isinstance(checked, ToolResult) else await tool_registry.execute(
                name, checked, replace(self.ctx, call_id=step, step_id=step, approval_checked=True))
            obs.status = "complete" if result.ok else "failed"
            if obs.capture_content:
                obs.output = result.value if result.ok else {"error": result.error}
            if result.ok and isinstance(result.value, dict):
                if name == "write_artifact":
                    self.emit("artifact.create", artifact=get_artifact(result.value["artifactId"]))
                elif name.startswith("deploy_"):
                    self.emit("deploy.status", deployment=result.value)
            value = result.value if result.ok else result.error
            content = []
            if result.ok and name == "read_attachment" and isinstance(checked, dict) and isinstance(value, dict):
                for item in load_attachments(self.ctx.conversation_id, [str(checked.get("attachmentId", "")).strip()]):
                    if data := encode_image(item):
                        value = {**value, "note": "Image included in the following content block."}
                        content.append({"type": "image", "mimeType": item.mime_type, "data": data})
            content.insert(0, {"type": "text", "text": json.dumps(value, ensure_ascii=False)})
            return {"content": content, "isError": not result.ok}

    async def dispatch(self, frame: dict) -> dict:
        method = frame.get("method")
        if method == "initialize":
            return {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                    "serverInfo": {"name": "agenthub", "version": "1.0"}}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [{"name": t.name, "description": t.description, "inputSchema": t.parameters}
                              for t in self.tools.values()]}
        if method == "tools/call":
            params = frame["params"]
            return await self.call(params["name"], params.get("arguments", {}))
        raise ValueError("Unknown MCP method")

    @asynccontextmanager
    async def listen(self) -> AsyncIterator[str]:
        app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
        active = set()

        @app.post("/mcp")
        async def handle(request: Request):
            if request.headers.get("origin") or not secrets.compare_digest(
                request.headers.get("authorization", ""), "Bearer " + self.token
            ):
                return Response(status_code=403)
            frame = await request.json()
            if not isinstance(frame, dict) or frame.get("jsonrpc") != "2.0":
                return Response(status_code=400)
            if "id" not in frame:
                return Response(status_code=202)
            active.add(asyncio.current_task())
            try:
                try:
                    data = {"result": await self.dispatch(frame)}
                except (KeyError, TypeError, ValueError):
                    data = {"error": {"code": -32602, "message": "Invalid MCP request"}}
                reply = {"jsonrpc": "2.0", "id": frame["id"], **data}
                if "text/event-stream" in request.headers.get("accept", ""):
                    return StreamingResponse(iter(["event: message\ndata: " + json.dumps(reply) + "\n\n"]),
                                             media_type="text/event-stream")
                return JSONResponse(reply)
            finally:
                active.discard(asyncio.current_task())

        with socket.socket() as sock, protect_mcp_token(self.token):
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            port = sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_config=None, lifespan="off"))
            # The parent FastAPI server owns process signals.
            server.capture_signals = nullcontext
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Local MCP server failed to start")
                    await asyncio.sleep(0.01)
                yield f"http://127.0.0.1:{port}/mcp"
            finally:
                self.token = secrets.token_urlsafe(32)
                for handler in list(active):
                    handler.cancel()
                server.should_exit = True
                await task
