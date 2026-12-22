"""Bot group resolution, mention routing, pre-dispatch validation, and live member execution."""
from __future__ import annotations

import re
import sqlite3
from uuid import uuid4

from app.db.client import db_read, db_tx, parse_json
from app.services import bot_identity, bot_service


def resolve_bot(db: sqlite3.Connection, bot_id: str, *, target_kind: str | None = None) -> dict:
    """Resolve a Bot or Bot Group into its live ordered members list."""
    kind, resolved_id = bot_identity.resolve_bot_reference(db, bot_id, target_kind=target_kind)
    if kind == "group":
        conv = db.execute("SELECT * FROM conversations WHERE id=? AND is_bot=1", (resolved_id,)).fetchone()
        if not conv or conv["archived"]:
            raise ValueError("Bot 群聊已归档、已删除或不存在，请重新选择")
        legacy = parse_json(conv["bot_group_json"], None)
        live = bot_service.build_live_bot_group(db, resolved_id, legacy)
        if not live or not live.get("members"):
            raise ValueError("Bot 群聊没有有效成员")
        return live

    bot_row = db.execute("SELECT * FROM bots WHERE id=?", (resolved_id,)).fetchone()
    if not bot_row or bot_row["state"] != "active":
        raise ValueError("Bot 已归档、已删除或不存在，请重新选择")
    purpose = bot_service._safe_read_soul_preview(resolved_id)
    agent_id = bot_row["agent_id"]
    if not agent_id and bot_row["workflow_id"]:
        primary = db.execute(
            """SELECT c.agent_ids FROM bot_chats bc JOIN conversations c ON c.id=bc.conversation_id
               WHERE bc.bot_id=? AND bc.is_primary=1 LIMIT 1""",
            (resolved_id,),
        ).fetchone()
        ids = parse_json(primary["agent_ids"], []) if primary else []
        agent_id = ids[0] if ids else "ag_orchestrator"
    member = {
        "id": resolved_id,
        "name": bot_row["name"],
        "avatar": bot_row["avatar"],
        "purpose": purpose,
        "agentId": agent_id or "",
        "workflowId": bot_row["workflow_id"],
        "state": bot_row["state"],
        "missing": False,
    }
    if bot_row["model_id"]:
        member["modelId"] = bot_row["model_id"]
    if bot_row["reasoning_effort"]:
        member["reasoningEffort"] = bot_row["reasoning_effort"]
    return {"members": [member], "defaultBotId": None}


def make_group(db: sqlite3.Connection, ids: list[str], default: str | None) -> dict:
    resolved_ids: list[str] = []
    members = []
    names = {"everyone", "所有人"}
    for key in ids:
        kind, canonical_id = bot_identity.resolve_bot_reference(db, key)
        if kind != "bot":
            raise ValueError("群聊不能作为群成员")
        if canonical_id in resolved_ids:
            raise ValueError("请选择至少两个不同的 Bot")
        resolved_ids.append(canonical_id)
        bots = resolve_bot(db, canonical_id, target_kind="bot")["members"]
        name = bots[0]["name"].strip().casefold()
        if name in names:
            raise ValueError("群成员不能重名或使用 everyone、所有人，请先修改 Bot 名称")
        names.add(name)
        members.append(bots[0])
    if len(members) < 2:
        raise ValueError("请选择至少两个不同的 Bot")
    resolved_default = None
    if default is not None:
        try:
            kind, resolved_default = bot_identity.resolve_bot_reference(db, default)
        except ValueError:
            resolved_default = default
        if resolved_default not in resolved_ids:
            raise ValueError("默认回复者必须是群成员")
    return {"members": members, "defaultBotId": resolved_default}


def audience(group: dict, content: str, explicit: list[str] | None = None) -> list[dict]:
    members = group["members"]
    targets = set(explicit or ())
    if not targets:
        names = {m["name"].strip().casefold(): m["id"] for m in members if m.get("name")}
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
    if not targets and group.get("defaultBotId"):
        targets.add(group["defaultBotId"])
    return [m for m in members if not targets or "everyone" in targets or m["id"] in targets]


def execution_identity(member: dict) -> dict:
    # Do not duplicate uploaded avatar blobs in every run, node snapshot and WebSocket event.
    return {k: v for k, v in member.items() if k != "avatar"}


def validate_and_resolve_group_recipients(
    members: list[dict],
    *,
    conversation_id: str,
    trigger_message_id: str | None = None,
) -> list[bot_identity.ResolvedBotContext]:
    """Pre-validate ALL selected recipients (identity, files, agent/workflow) before persisting user message."""
    from app.workflow import repository
    from app.workflow.graph_validator import Graph, Plan

    resolved: list[bot_identity.ResolvedBotContext] = []
    with db_tx() as db:
        agents = {r[0] for r in db.execute("SELECT id FROM agents")}
        for member in members:
            if member.get("missing"):
                raise ValueError(f"群成员「{member.get('name') or member['id']}」已缺失，请先修复群成员配置")
            ctx = bot_identity.resolve_bot_identity(
                db,
                bot_id=member["id"],
                entry_kind="group_chat",
                conversation_id=conversation_id,
                trigger_message_id=trigger_message_id,
                persist_audit=False,
            )
            if ctx.workflow_id:
                try:
                    graph = repository.get_workflow(ctx.workflow_id, transaction=db)
                    Plan(Graph.model_validate(graph), agents, workflow_id=ctx.workflow_id,
                         workflow_loader=repository.get_workflow)
                except (LookupError, ValueError) as exc:
                    raise ValueError(f"{ctx.bot_name} 的编排不可用，请检查编排") from exc
            elif not ctx.agent_id or ctx.agent_id not in agents:
                raise ValueError(f"{ctx.bot_name} 的 Agent 已不可用")
            resolved.append(ctx)
    return resolved


def validate_recipients(members: list[dict], conversation_id: str | None = None) -> None:
    """Backward-compatible wrapper for checking all selected dependencies before dispatch."""
    if conversation_id is not None:
        validate_and_resolve_group_recipients(members, conversation_id=conversation_id)
        return
    from app.workflow import repository
    from app.workflow.graph_validator import Graph, Plan

    with db_read() as db:
        agents = {r[0] for r in db.execute("SELECT id FROM agents")}
        for member in members:
            if member.get("missing") or member.get("state") in ("archived", "pending", "corrupted"):
                raise ValueError(f"{member['name']} 当前不可用（已归档或缺失）")
            if workflow_id := member.get("workflowId"):
                try:
                    graph = repository.get_workflow(workflow_id, transaction=db)
                    Plan(Graph.model_validate(graph), agents, workflow_id=workflow_id,
                         workflow_loader=repository.get_workflow)
                except (LookupError, ValueError) as exc:
                    raise ValueError(f"{member['name']} 的编排不可用，请检查编排") from exc
            elif member["agentId"] not in agents:
                raise ValueError(f"{member['name']} 的 Agent 已不可用")


def dispatch_members(
    members: list[dict] | list[bot_identity.ResolvedBotContext],
    message: dict,
    rollback_snapshot=None,
) -> list[str]:
    from app.runner.agent_runner import agent_runner
    from app.workflow.workflow_engine import workflow_engine

    runs = []
    for selected in members:
        if isinstance(selected, bot_identity.ResolvedBotContext):
            ctx = selected
            with db_tx() as db:
                bot_identity.record_bot_run_context(
                    db,
                    ctx,
                    trigger_message_id=message["id"],
                    conversation_id=message["conversationId"],
                )
            member = execution_identity(ctx.to_snapshot_dict())
        else:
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
