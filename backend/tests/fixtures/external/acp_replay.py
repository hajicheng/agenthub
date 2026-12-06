import json
import sys
from pathlib import Path


def emit(**frame):
    print(json.dumps({"jsonrpc": "2.0", **frame}), flush=True)


def update(session, **data):
    emit(method="session/update", params={"sessionId": session, "update": data})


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
            assert params["mcpServers"][0]["url"].startswith("http://127.0.0.1:")
        resumed = method == "session/load"
        if resumed:
            update(session, sessionUpdate="agent_message_chunk", content={"type": "text", "text": "old replay"})
        result = {"sessionId": session, "configOptions": [{"type": "select", "id": "model", "category": "model",
                    "currentValue": "fixture", "options": [{"value": "fixture", "name": "Fixture"}]}]}
    elif method == "session/prompt":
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
