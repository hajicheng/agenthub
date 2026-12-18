import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.adapters.claude_code_adapter import ClaudeCodeAdapter, anthropic_messages
from app.adapters.external.adapter import ExternalProviderAdapter
from app.adapters.multimodal import prepare_images
from app.adapters.types import AdapterInput
from app.observability import _content_preview
from app.adapters.multimodal import build_openai_user_content, load_attachments
from app.db.client import close_db, db_tx, init_db
from app.runner.agent_runner import AgentRunner
from app.runner.orchestration_graph import DelegationRequest
from app.services.attachment_service import upload_attachment
from app.services.conversation_context import build_history_for, estimate_tokens
from app.services.provider_mcp import AgentHubLocalMcpServer
from app.tools.types import ToolContext


@pytest.fixture
def upload(tmp_path):
    close_db()
    init_db(":memory:")
    with db_tx() as db:
        db.execute("INSERT INTO conversations(id,title,mode,agent_ids,created_at,updated_at) VALUES('c','Test','single','[]',0,0)")
        db.execute("INSERT INTO workspaces(id,conversation_id,root_path,created_at) VALUES('w','c',?,0)", (str(tmp_path),))
    yield lambda name="img.png", data=b"png": upload_attachment(conversation_id="c", file_name=name, content=data)
    close_db()


def test_image_only_and_limits(upload):
    ids = [upload()["id"] for _ in range(6)]
    items = load_attachments("c", ids)
    content = build_openai_user_content("", items, supports_vision=True)
    blocks = anthropic_messages([{"role": "user", "content": content}])[0]["content"]
    assert blocks[0]["text"].startswith("请查看") and ids[-1] in blocks[0]["text"]
    assert len(blocks) == 6 and blocks[1]["source"]["data"] == "cG5n"
    assert load_attachments("other", ids) == []
    assert "read_attachment" in build_openai_user_content("", items, supports_vision=False)
    svg = upload("vector.svg", b"<svg/>")
    assert svg["kind"] == "file"
    large = upload(data=bytes(5 * 1024 * 1024 + 1))
    items = load_attachments("c", [svg["id"], large["id"]])
    assert isinstance(build_openai_user_content("", items, supports_vision=True), str)


def test_recent_history(upload):
    for i in range(5):
        parts = [{"type": "image_attachment", "fileName": "img.png", "attachmentId": upload()["id"]}
                 for _ in range(2 if i == 4 else 1)]
        with db_tx() as db:
            db.execute("""INSERT INTO messages(id,conversation_id,role,parts,status,created_at)
                          VALUES(?,'c','user',?,'complete',?)""", (str(i), json.dumps(parts), i))
    history = build_history_for(conversation_id="c", current_agent_id="ag_pm", supports_vision=True)
    assert [len(m["content"]) - 1 if isinstance(m["content"], list) else 0 for m in history] == [0, 0, 1, 1, 2]
    assert 2400 < estimate_tokens(history[-1]["content"]) < 2500
    assert all(isinstance(m["content"], str) for m in build_history_for(conversation_id="c", current_agent_id="ag_pm"))


def test_image_trace_redaction():
    uri = "data:image/png;base64,cG5n"
    block = {"type": "image_url", "image_url": {"url": uri}}
    assert _content_preview([block, "attachment " + uri], ()) == ["[image:image/png,3B]", "attachment [image:image/png,3B]"]


async def test_claude_first_turn(upload, monkeypatch):
    client = MagicMock()
    monkeypatch.setattr("app.adapters.claude_code_adapter.AsyncAnthropic", client)
    seen = []

    async def capture(inp, abort, model, content, tools, generate):
        seen.extend(anthropic_messages([{"role": "user", "content": content}]))
        yield {"type": "message.end"}

    monkeypatch.setattr("app.adapters.claude_code_adapter.run_model_loop", capture)
    inp = AdapterInput("a", "c", "r", "", ".", "system", "test", "http://localhost", None, [],
                       attachments=load_attachments("c", [upload()["id"]]), supports_vision=True)
    assert [event async for event in ClaudeCodeAdapter().stream(inp, asyncio.Event())]
    text, image = seen[0]["content"]
    assert text["text"].strip() and image["type"] == "image" and image["source"]["data"] == "cG5n"


async def test_mcp_read_attachment(upload):
    server = AgentHubLocalMcpServer(ToolContext("c", ".", "ag_pm", "r", asyncio.Event()), None, lambda *args: None)
    result = await server.call("read_attachment", {"attachmentId": upload()["id"]})
    assert result["content"][1] == {"type": "image", "mimeType": "image/png", "data": "cG5n"}
    assert "metadata only" not in result["content"][0]["text"]
    assert "cG5n" not in result["content"][0]["text"]


def test_attachment_mime_and_file_hint(upload):
    row = upload_attachment(conversation_id="c", file_name="photo.jpg", content=b"jpeg", content_type="image/jpg")
    assert (row["kind"], row["mimeType"]) == ("image", "image/jpeg")
    doc = upload("memo.txt")
    text, images = prepare_images("Read", load_attachments("c", [doc["id"]]), True)
    assert not images and doc["id"] in text and "read_attachment" in text and "识图" not in text


@pytest.mark.parametrize("kind", ["cursor", "muse"])
async def test_text_only_steer_keeps_image_reference(upload, kind):
    key = upload()["id"]
    items = load_attachments("c", [key])
    client = SimpleNamespace(notifications=asyncio.Queue())
    calls = {}

    async def call(method, params):
        calls[method] = params
        if method == "turn.steer":
            client.notifications.put_nowait({"method": "runtime.event", "params": {"type": "result"}})
        return {"id": "thread", "turnId": "turn"}

    client.call = call
    inp = AdapterInput("ag", "c", "r", "first", ".", "sys", None, None, None, [], attachments=items, supports_vision=True)
    instance = SimpleNamespace(driverKind=kind, config=SimpleNamespace(binaryPath=None, launchArgs=[]))
    inp.external_session = SimpleNamespace(client=client, instance=instance, native_thread=None, instance_id="test")
    inp.provider_events = asyncio.Queue()
    inp.mcp_server = SimpleNamespace(token="test")
    inp.next_steer = lambda: ("queue", "", items)
    inp.finish_steer = lambda *_: None
    async with asyncio.timeout(3):
        async for _ in ExternalProviderAdapter()._stream_turn(inp, asyncio.Event()):
            pass
    assert calls["turn.start"]["images"][0]["data"] == "cG5n"
    assert key in calls["turn.steer"]["text"] and "read_attachment" in calls["turn.steer"]["text"]
    assert not calls["turn.steer"].get("images")


@pytest.mark.parametrize("selection", ["inherit", "none", "explicit"])
async def test_delegate_image_selection(upload, monkeypatch, selection):
    first, second = upload()["id"], upload()["id"]
    with db_tx() as db:
        db.execute("""INSERT INTO messages(id,conversation_id,role,parts,status,created_at)
                      VALUES('m','c','user',?,'complete',0)""",
                   (json.dumps([{"type": "image_attachment", "attachmentId": first}]),))
        db.execute("""INSERT INTO agent_runs(id,conversation_id,agent_id,status,state,started_at)
                      VALUES('parent','c','ag_pm','running','running',0)""")
    runner = AgentRunner()
    monkeypatch.setattr(runner, "_schedule", lambda row: None)
    execute = AsyncMock(return_value={})
    monkeypatch.setattr(runner, "_execute_simple_run", execute)
    monkeypatch.setattr(runner, "_finish_run", AsyncMock())
    ids = {"inherit": None, "none": [], "explicit": [second]}[selection]
    request = DelegationRequest(agentId="ag_frontend", task="Look", attachmentIds=ids)
    args = dict(agent_id=request.agentId, conversation_id="c", trigger_message_id="m",
                parent_run_id="parent", override_prompt=request.task)
    run_id = runner.start_run(**args, delegation=request, request_id="delegate:parent:child")
    await runner._execute_run(**args, run_id=run_id, abort_event=asyncio.Event(), observation=SimpleNamespace())
    assert [a.id for a in execute.call_args.kwargs["attachments"]] == ([first] if ids is None else ids)
