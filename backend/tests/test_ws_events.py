import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient

from app.routers import misc, ws
from app.services.event_bus import EventBus


@pytest.fixture
def transport(monkeypatch):
    bus = EventBus(buffer_size=2)
    monkeypatch.setattr(ws, "event_bus", bus)

    @asynccontextmanager
    async def lifespan(app):
        app.state.ws_shutdown = asyncio.Event()
        app.state.ws_connections = set()
        yield
        await ws.shutdown(app)

    app = FastAPI(lifespan=lifespan)
    app.include_router(ws.router)
    app.include_router(misc.router)
    with TestClient(app, base_url="http://localhost:8123") as client:
        yield client, bus


def request(socket, method, data=None):
    socket.send_json({"type": "request", "id": "request-1", "method": method, "data": data or {}, "timestamp": 0})


def test_health_initialization_heartbeat_and_live_delivery(transport):
    client, bus = transport
    assert client.get("/api/health").json() == {"backendPort": 8123}
    with client.websocket_connect("/api/ws/events", headers={"Origin": "http://localhost:3000"}) as socket:
        request(socket, "init")
        response = socket.receive_json()
        assert response["data"] == {"mode": "replay", "latestEventId": bus.last_event_id()}
        assert response["refId"] == "request-1" and response["code"] == 0
        event = {"type": "tool.approval.pending", "timestamp": 1, "conversationId": "conv"}
        entry = bus.publish(event)
        notice = socket.receive_json()
        assert (notice["type"], notice["method"], notice["eventId"], notice["data"]) == (
            "notification", "stream.event", entry.id, event,
        )
        request(socket, "ping")
        assert socket.receive_json()["code"] == 0
    assert not bus._subscribers


def test_replay_precedes_ack_and_live_notifications(transport):
    client, bus = transport
    previous = bus.publish({"type": "message.start"})
    missed = bus.publish({"type": "part.delta"})
    with client.websocket_connect("/api/ws/events") as socket:
        request(socket, "init", {"lastEventId": previous.id})
        assert socket.receive_json()["eventId"] == missed.id
        live = bus.publish({"type": "message.end"})
        assert socket.receive_json()["data"] == {"mode": "replay", "latestEventId": missed.id}
        assert socket.receive_json()["eventId"] == live.id


@pytest.mark.parametrize("cursor", ["old-4", "malformed", "expired"])
def test_unrecoverable_cursors_trigger_resync_then_continue_live(transport, cursor):
    client, bus = transport
    if cursor == "expired":
        cursor = bus.last_event_id()
        for _ in range(5):
            bus.publish({"type": "part.delta"})
    with client.websocket_connect("/api/ws/events") as socket:
        request(socket, "init", {"lastEventId": cursor})
        assert socket.receive_json()["data"] == {"mode": "resync", "latestEventId": bus.last_event_id()}
        event = bus.publish({"type": "run.end"})
        assert socket.receive_json()["eventId"] == event.id


def test_rejects_external_origins_and_requests_before_initialization(transport):
    client, _ = transport
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/ws/events", headers={"Origin": "https://example.com"}):
            pytest.fail("External origin was allowed")
    with client.websocket_connect("/api/ws/events") as socket:
        request(socket, "ping")
        assert socket.receive_json()["code"] == 409
        assert socket.receive()["code"] == 1008


def test_shutdown_closes_websocket_and_unsubscribes(transport):
    client, bus = transport
    with client.websocket_connect("/api/ws/events") as socket:
        request(socket, "init")
        assert socket.receive_json()["code"] == 0
        socket.portal.call(ws.shutdown, client.app)
        assert socket.receive()["code"] == 1001
    assert not bus._subscribers


def test_repeated_resync_and_disconnect_does_not_escape_testclient(transport):
    client, bus = transport
    for _ in range(100):
        with client.websocket_connect("/api/ws/events") as socket:
            request(socket, "init", {"lastEventId": "old-4"})
            assert socket.receive_json()["data"]["mode"] == "resync"
            entry = bus.publish({"type": "run.end"})
            assert socket.receive_json()["eventId"] == entry.id
    assert not bus._subscribers
    assert not client.app.state.ws_connections


async def test_cancellation_after_client_disconnect_releases_subscription(monkeypatch):
    bus = EventBus()
    monkeypatch.setattr(ws, "event_bus", bus)
    app = FastAPI()
    app.state.ws_shutdown = asyncio.Event()
    app.state.ws_connections = set()
    frames = iter([
        {"type": "websocket.connect"},
        {"type": "websocket.receive", "text": '{"type":"request","id":"1","method":"init","data":{},"timestamp":0}'},
    ])

    async def receive():
        frame = next(frames, None)
        if frame is None:
            raise asyncio.CancelledError
        return frame

    async def send(_frame):
        pass

    socket = WebSocket({"type": "websocket", "app": app, "headers": []}, receive, send)
    await ws.stream_events(socket)
    assert not bus._subscribers
    assert not app.state.ws_connections


async def test_ping_waits_for_an_in_progress_notification(monkeypatch):
    bus = EventBus()
    monkeypatch.setattr(ws, "event_bus", bus)
    app = FastAPI()
    app.state.ws_shutdown = asyncio.Event()
    app.state.ws_connections = set()
    incoming = asyncio.Queue()
    sent = asyncio.Queue()
    notification_started = asyncio.Event()
    release_notification = asyncio.Event()

    async def send(frame):
        if frame["type"] == "websocket.send" and json.loads(frame["text"])["type"] == "notification":
            notification_started.set()
            await release_notification.wait()
        sent.put_nowait(frame)

    def send_request(method):
        incoming.put_nowait({"type": "websocket.receive", "text": json.dumps({
            "type": "request", "id": method, "method": method, "data": {}, "timestamp": 0,
        })})

    socket = WebSocket({"type": "websocket", "app": app, "headers": []}, incoming.get, send)
    incoming.put_nowait({"type": "websocket.connect"})
    send_request("init")
    connection = asyncio.create_task(ws.stream_events(socket))
    try:
        assert (await asyncio.wait_for(sent.get(), 1))["type"] == "websocket.accept"
        assert json.loads((await asyncio.wait_for(sent.get(), 1))["text"])["method"] == "init"
        bus.publish({"type": "message.end"})
        await asyncio.wait_for(notification_started.wait(), 1)
        send_request("ping")
        await asyncio.sleep(0)
        release_notification.set()
        assert json.loads((await asyncio.wait_for(sent.get(), 1))["text"])["method"] == "stream.event"
        assert json.loads((await asyncio.wait_for(sent.get(), 1))["text"])["method"] == "ping"
    finally:
        incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(connection, 1)


async def test_shutdown_does_not_wait_indefinitely_for_stalled_close(monkeypatch):
    app = FastAPI()
    app.state.ws_shutdown = asyncio.Event()
    stalled = asyncio.get_running_loop().create_future()
    app.state.ws_connections = {stalled}
    monkeypatch.setattr(ws, "SHUTDOWN_TIMEOUT_SECONDS", 0.01, raising=False)
    try:
        await asyncio.wait_for(ws.shutdown(app), timeout=0.5)
        assert app.state.ws_shutdown.is_set()
        assert not stalled.done()
    finally:
        stalled.cancel()
