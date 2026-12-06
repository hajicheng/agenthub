"""Replay the app-server thread and turn protocol without network access."""

import json
import sys
from pathlib import Path


def send(**frame):
    print(json.dumps({"jsonrpc": "2.0", **frame}), flush=True)


thread = json.loads(Path(__file__).with_name("codex-thread.json").read_text())["result"]["thread"]
for line in sys.stdin:
    frame = json.loads(line)
    if "id" not in frame:
        continue
    method = frame["method"]
    if method == "initialize":
        result = {"userAgent": "codex/fixture"}
    elif method in ("thread/start", "thread/resume"):
        result = {"thread": thread}
        resumed = method == "thread/resume"
    elif method == "turn/start":
        result = {"turn": {"id": "t1"}}
    elif method == "thread/unsubscribe":
        result = {"status": "unsubscribed"}
    else:
        send(id=frame["id"], error={"code": -32601, "message": "Unknown replay method"})
        continue
    send(id=frame["id"], result=result)
    if method == "turn/start":
        send(method="item/agentMessage/delta", params={"itemId": "i1", "delta": "resumed" if resumed else "started"})
        item = {"id": "call-1", "type": "commandExecution", "command": "echo replay", "aggregatedOutput": "replay"}
        for _ in range(2):
            send(method="item/started", params={"item": item})
            send(method="item/completed", params={"item": item})
        send(method="item/agentMessage/delta", params={"itemId": "i2", "delta": "done"})
        send(method="turn/completed", params={"turn": {"id": "t1", "status": "completed"}})
    if method == "thread/unsubscribe":
        send(method="thread/closed", params={"threadId": thread["id"]})
