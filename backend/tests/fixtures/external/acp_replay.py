import json
import sys
from http.client import HTTPConnection
from urllib.parse import urlsplit
from pathlib import Path


def emit(**frame):
    print(json.dumps({"jsonrpc": "2.0", **frame}), flush=True)


def update(session, **data):
    emit(method="session/update", params={"sessionId": session, "update": data})


def call_tool(server, name, arguments):
    url = urlsplit(server["url"])
    assert url.hostname == "127.0.0.1"
    headers = {item["name"]: item["value"] for item in server["headers"]}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    connection = HTTPConnection(url.hostname, url.port, timeout=3)
    try:
        connection.request("POST", url.path, json.dumps(body), {**headers, "Content-Type": "application/json"})
        result = json.load(connection.getresponse())["result"]
        assert not result["isError"]
        return json.loads(result["content"][0]["text"])
    finally:
        connection.close()


session = "acp-replay"
resumed = False
for line in sys.stdin:
    frame = json.loads(line)
    method, params = frame.get("method"), frame.get("params", {})
    if method is None and frame.get("id") == "write":
        assert frame["result"] == {}, frame
        update(session, sessionUpdate="agent_message_chunk", content={"type": "text", "text": "resumed" if resumed else "started"})
        emit(id=prompt_id, result={"stopReason": "end_turn", "usage": {"input_tokens": 12, "outputTokens": 4}})
        continue
    if "id" not in frame:
        continue
    if method == "initialize":
        assert params["protocolVersion"] == 1 and params["clientCapabilities"]["fs"]["writeTextFile"]
        result = {"protocolVersion": 1, "agentInfo": {"name": "ACP replay", "version": "1.0.0"},
                  "authMethods": [{"type": "agent", "id": "fixture-auth", "name": "Fixture auth"}],
                  "agentCapabilities": {"loadSession": True, "mcpCapabilities": {"http": True}}}
    elif method in ("session/new", "session/load"):
        cwd = Path(params["cwd"])
        if params["mcpServers"]:
            server = params["mcpServers"][0]
            assert server["url"].startswith("http://127.0.0.1:")
        resumed = method == "session/load"
        if resumed:
            update(session, sessionUpdate="agent_message_chunk", content={"type": "text", "text": "old replay"})
        result = {"sessionId": session, "configOptions": [{"type": "select", "id": "model", "category": "model",
                    "currentValue": "fixture", "options": [{"value": "fixture", "name": "Fixture"}]}]}
    elif method == "session/prompt":
        if resumed:
            runs = call_tool(server, "list_agent_runs", {"states": ["complete"]})["runs"]
            previous = call_tool(server, "read_agent_output", {"runId": runs[0]["runId"]})
            assert previous["summary"] == "started"
        prompt_id = frame["id"]
        call = {"toolCallId": "tool1", "title": "Write", "status": "in_progress"}
        update(session, sessionUpdate="tool_call", **call)
        update(session, sessionUpdate="tool_call_update", toolCallId="tool1", status="completed")
        emit(id="write", method="fs/write_text_file",
             params={"sessionId": session, "path": str(cwd / "acp-replay.txt"), "content": "written through sandbox"})
        continue
    elif method == "session/set_config_option":
        result = {"configOptions": []}
    elif method == "authenticate":
        result = {}
    else:
        emit(id=frame["id"], error={"code": -32601, "message": "Unexpected method"})
        continue
    emit(id=frame["id"], result=result)
