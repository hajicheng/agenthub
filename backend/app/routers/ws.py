from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any, Literal
from urllib.parse import urlsplit

from anyio import CancelScope
from fastapi import APIRouter, FastAPI, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field

from app.services.event_bus import SequencedEvent, event_bus

router = APIRouter()
SHUTDOWN_TIMEOUT_SECONDS = 5.0


class RequestFrame(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    type: Literal["request"]
    id: str = Field(min_length=1)
    method: str = Field(min_length=1)
    data: dict[str, Any]
    timestamp: int


class InitData(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    lastEventId: str | None = None


def _local_origin(origin: str | None) -> bool:
    if origin is None:
        return True
    try:
        url = urlsplit(origin)
        return url.scheme in {"http", "https"} and url.hostname in {"localhost", "127.0.0.1", "::1"}
    except ValueError:
        return False


async def _respond(
    socket: WebSocket,
    send_lock: asyncio.Lock,
    request: RequestFrame,
    data: dict[str, Any] | None = None,
    *,
    code: int = 0,
    message: str = "OK",
) -> None:
    async with send_lock:
        await socket.send_json({
            "type": "response",
            "refId": request.id,
            "method": request.method,
            "code": code,
            "message": message,
            "data": data,
            "timestamp": int(time.time() * 1000),
        })


async def _notify(socket: WebSocket, send_lock: asyncio.Lock, entry: SequencedEvent) -> None:
    if entry.event.get("type") in {"workflow.canvas.patch", "workflow.node.updated"}:
        return
    async with send_lock:
        await socket.send_json({
            "type": "notification",
            "method": "stream.event",
            "eventId": entry.id,
            "data": entry.event,
            "timestamp": int(time.time() * 1000),
        })


async def _receive_requests(socket: WebSocket, send_lock: asyncio.Lock) -> None:
    while True:
        request = RequestFrame.model_validate_json(await socket.receive_text())
        if request.method == "ping":
            await _respond(socket, send_lock, request)
        else:
            await _respond(socket, send_lock, request, code=404, message="Unknown method")


async def _send_events(socket: WebSocket, send_lock: asyncio.Lock, queue: asyncio.Queue[SequencedEvent]) -> None:
    while True:
        await _notify(socket, send_lock, await queue.get())


async def _cancel_tasks(*tasks: asyncio.Task[Any]) -> None:
    # Preserve Starlette's cancellation while waiting for the cancelled children to clean up.
    with CancelScope(shield=True):
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _serve(socket: WebSocket) -> None:
    send_lock = asyncio.Lock()
    request = RequestFrame.model_validate_json(await asyncio.wait_for(socket.receive_text(), timeout=15))
    if request.method != "init":
        await _respond(socket, send_lock, request, code=409, message="Initialize the connection first")
        await socket.close(code=1008)
        return
    try:
        cursor = InitData.model_validate(request.data).lastEventId
    except ValueError:
        await _respond(socket, send_lock, request, code=400, message="Invalid init data")
        await socket.close(code=1008)
        return

    mode, replay, latest_id, queue, unsubscribe = event_bus.subscribe_since(cursor)
    tasks = []
    try:
        for entry in replay:
            await _notify(socket, send_lock, entry)
        await _respond(socket, send_lock, request, {"mode": mode, "latestEventId": latest_id})
        tasks = [
            asyncio.create_task(_receive_requests(socket, send_lock)),
            asyncio.create_task(_send_events(socket, send_lock, queue)),
        ]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if not task.cancelled():
                task.result()
    finally:
        unsubscribe()
        await _cancel_tasks(*tasks)


async def shutdown(app: FastAPI) -> None:
    app.state.ws_shutdown.set()
    connections = tuple(app.state.ws_connections)
    if connections:
        await asyncio.wait(connections, timeout=SHUTDOWN_TIMEOUT_SECONDS)


@router.websocket("/api/ws/events")
async def stream_events(socket: WebSocket) -> None:
    await track_connection(socket, _serve)


async def track_connection(socket: WebSocket, handler: Callable[[WebSocket], Awaitable[None]]) -> None:
    if not _local_origin(socket.headers.get("origin")):
        await socket.close(code=1008)
        return
    connections = socket.app.state.ws_connections
    closed = asyncio.get_running_loop().create_future()
    connections.add(closed)
    try:
        await socket.accept()
        await _run_connection(socket, handler)
    finally:
        connections.discard(closed)
        closed.set_result(None)


async def _run_connection(socket: WebSocket, handler: Callable[[WebSocket], Awaitable[None]]) -> None:
    serve = asyncio.create_task(handler(socket))
    stopping = asyncio.create_task(socket.app.state.ws_shutdown.wait())
    try:
        done, _ = await asyncio.wait((serve, stopping), return_when=asyncio.FIRST_COMPLETED)
        if serve in done:
            if not serve.cancelled():
                serve.result()
            return
        await _cancel_tasks(serve)
        await socket.close(code=1001)
    except (WebSocketDisconnect, OSError):
        pass
    except (ValueError, KeyError, TimeoutError):
        with suppress(WebSocketDisconnect, OSError):
            await socket.close(code=1008)
    finally:
        await _cancel_tasks(serve, stopping)
