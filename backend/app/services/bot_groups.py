"""Bot identities are independent of the underlying Agent and its private chat."""
from __future__ import annotations

import re
import sqlite3
from uuid import uuid4

from app.db.client import row_to_conversation


def resolve_bot(db: sqlite3.Connection, bot_id: str) -> dict:
    row = db.execute("SELECT * FROM conversations WHERE id=? AND is_bot=1 AND archived=0", (bot_id,)).fetchone()
    if not row:
        raise ValueError("Bot 已归档、已删除或不存在，请重新选择")
    bot = row_to_conversation(row)
    if bot["botGroup"]:
        return bot["botGroup"]
    agent_id = bot["agentIds"][0]
    config = bot["runtimeOverrides"].get("agents", {}).get(agent_id, {})
    return {"members": [{
        "id": bot_id, "name": bot["title"], "agentId": agent_id,
        "workflowId": bot["workflowId"], **(bot["botProfile"] or {}),
        **{key: config[key] for key in ("modelId", "reasoningEffort") if config.get(key)},
    }], "defaultBotId": None}


def make_group(db: sqlite3.Connection, ids: list[str], default: str | None) -> dict:
    if len(set(ids)) != len(ids) or len(ids) < 2:
        raise ValueError("请选择至少两个不同的 Bot")
    if default is not None and default not in ids:
        raise ValueError("默认回复者必须是群成员")
    members = []
    names = {"everyone", "所有人"}
    for key in ids:
        bots = resolve_bot(db, key)["members"]
        if len(bots) != 1:
            raise ValueError("群聊不能作为群成员")
        name = bots[0]["name"].strip().casefold()
        if name in names:
            raise ValueError("群成员不能重名或使用 everyone、所有人，请先修改 Bot 名称")
        names.add(name)
        members.append(bots[0])
    return {"members": members, "defaultBotId": default}


def audience(group: dict, content: str, explicit: list[str] | None = None) -> list[dict]:
    members = group["members"]
    targets = set(explicit or ())
    if not targets:
        names = {m["name"].casefold(): m["id"] for m in members}
        names.update({"everyone": "everyone", "所有人": "everyone"})
        options = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
        content = re.sub(r"<quoted_selection\b[^>]*>.*?</quoted_selection>", " ", content, flags=re.S)
        text = re.sub(r"```[\s\S]*?```|`[^`\n]*`|^>.*$", "", content, flags=re.M)
        targets = {names[m.group(1)] for m in re.finditer(
            rf"(?<![\w@])@({options})(?![\w-])", text.casefold())}
        if not targets and re.search(r"(?<![\w@])@\w", text):
            raise ValueError("未找到指定的群成员")
    if targets - {"everyone", *(m["id"] for m in members)}:
        raise ValueError("仅可指定群内 Bot")
    if not targets and group["defaultBotId"]:
        targets.add(group["defaultBotId"])
    return [m for m in members if not targets or "everyone" in targets or m["id"] in targets]


def execution_identity(member: dict) -> dict:
    # Do not duplicate uploaded avatar blobs in every run, node snapshot and WebSocket event.
    return {k: v for k, v in member.items() if k != "avatar"}


def validate_recipients(members: list[dict]) -> None:
    """Check all selected dependencies before persisting or dispatching a group turn."""
    from app.db.client import db_read
    from app.workflow import repository
    from app.workflow.graph_validator import Graph, Plan

    with db_read() as db:
        agents = {r[0] for r in db.execute("SELECT id FROM agents")}
        for member in members:
            if workflow_id := member.get("workflowId"):
                try:
                    graph = repository.get_workflow(workflow_id, transaction=db)
                    Plan(Graph.model_validate(graph), agents, workflow_id=workflow_id,
                         workflow_loader=repository.get_workflow)
                except (LookupError, ValueError) as exc:
                    raise ValueError(f"{member['name']} 的编排不可用，请检查编排") from exc
            elif member["agentId"] not in agents:
                raise ValueError(f"{member['name']} 的 Agent 已不可用")


def dispatch_members(members: list[dict], message: dict, rollback_snapshot=None) -> list[str]:
    from app.runner.agent_runner import agent_runner
    from app.workflow.workflow_engine import workflow_engine

    runs = []
    for selected in members:
        member = execution_identity(selected)
        if member.get("workflowId"):
            parts = message["parts"]
            workflow_engine.start(member["workflowId"], f"bot:{uuid4()}", {
                "text": "\n".join(p["content"] for p in parts if p["type"] == "text"),
                "attachmentIds": [p["attachmentId"] for p in parts if "attachmentId" in p],
                "triggerMessageId": message["id"],
            }, conversation_id=message["conversationId"], bot_member=member)
        else:
            runs.append(agent_runner.start_run(
                agent_id=member["agentId"], conversation_id=message["conversationId"],
                trigger_message_id=message["id"], bot_member=member, rollback_snapshot=rollback_snapshot,
            ))
    return runs