"""Standalone Bot lifecycle, multi-chat management, group membership, and memory grants."""
from __future__ import annotations

import base64
import json
import sqlite3
import time
from contextlib import nullcontext, suppress
from typing import Any
from uuid import uuid4

from app.config import get_workspaces_root
from app.db.client import db_read, db_tx, parse_json, row_to_conversation
from app.ids import new_bot_id
from app.services import bot_files
from app.services.conversation_service import create_conversation, workflow_conversation_roster
from app.workflow import repository as workflows

BUILTIN_AVATARS = ("penguin", "owl", "fox", "cat", "bear", "rabbit")
RESERVED_BOT_NAMES = {"everyone", "所有人"}

REVIEW_SOUL_TEMPLATE = (
    "你负责代码审查。优先发现会导致数据丢失、错误结果或行为回退的问题。\n"
    "先列出具体问题，再给出验证建议。每条问题写明文件、行号、触发条件和影响。\n"
    "缺少证据时标记待验证。没有发现问题时说明已检查的范围。\n"
    "仅在用户明确要求时修改文件。"
)


def validate_avatar(value: str) -> str:
    if value in BUILTIN_AVATARS:
        return value
    prefix = "data:image/jpeg;base64,"
    if isinstance(value, str) and value.startswith(prefix) and len(value) <= 49152:
        try:
            image = base64.b64decode(value[len(prefix):], validate=True)
            if image.startswith(b"\xff\xd8\xff") and image.endswith(b"\xff\xd9"):
                return value
        except Exception:
            pass
    raise ValueError("Invalid Bot avatar")


def _safe_read_soul_preview(bot_id: str) -> str:
    try:
        content, _ = bot_files.read_managed_file(bot_id, "soul")
        return content
    except Exception:
        return ""


def _bot_chats_for(conn: sqlite3.Connection, bot_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT bc.conversation_id, bc.is_primary, bc.created_at,
                  c.title, c.archived, c.updated_at,
                  w.mode AS ws_mode, w.bound_path AS ws_bound_path
           FROM bot_chats bc
           JOIN conversations c ON c.id = bc.conversation_id
           LEFT JOIN workspaces w ON w.conversation_id = c.id
           WHERE bc.bot_id = ?
           ORDER BY bc.is_primary DESC, c.updated_at DESC, bc.created_at ASC""",
        (bot_id,),
    ).fetchall()
    return [
        {
            "conversationId": r["conversation_id"],
            "title": r["title"],
            "isPrimary": bool(r["is_primary"]),
            "archived": bool(r["archived"]),
            "workspaceMode": r["ws_mode"] or "sandbox",
            "workspaceBoundPath": r["ws_bound_path"],
            "createdAt": r["created_at"],
            "updatedAt": r["updated_at"],
        }
        for r in rows
    ]


def _bot_impacts(conn: sqlite3.Connection, bot_id: str) -> dict[str, list[dict[str, Any]]]:
    group_rows = conn.execute(
        """SELECT DISTINCT c.id, c.title
           FROM bot_group_members gm
           JOIN conversations c ON c.id = gm.group_conversation_id
           WHERE gm.bot_id = ?
           ORDER BY c.updated_at DESC""",
        (bot_id,),
    ).fetchall()
    group_ids = {r["id"] for r in group_rows}
    groups = [{"id": r["id"], "name": r["title"]} for r in group_rows]

    workflows_list: list[dict[str, Any]] = []
    for wf in conn.execute("SELECT id, name, nodes_json FROM workflows ORDER BY updated_at DESC").fetchall():
        nodes = parse_json(wf["nodes_json"], [])
        if not isinstance(nodes, list):
            continue
        matched_nodes: list[str] = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            data = node.get("data")
            if not isinstance(data, dict) or data.get("kind") != "bot":
                continue
            ref = data.get("botId")
            if ref == bot_id or ref in group_ids:
                matched_nodes.append(str(node.get("id") or ""))
        if matched_nodes:
            workflows_list.append({"id": wf["id"], "name": wf["name"], "nodeIds": matched_nodes})
    return {"groups": groups, "workflows": workflows_list}


def _bot_memory_grants(conn: sqlite3.Connection, bot_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT bot_id, scope_kind, scope_id, node_id, grant_id, created_at, updated_at
           FROM bot_memory_grants WHERE bot_id = ?
           ORDER BY scope_kind, scope_id, node_id""",
        (bot_id,),
    ).fetchall()
    grants: list[dict[str, Any]] = []
    for r in rows:
        label = r["scope_id"]
        if r["scope_kind"] == "group_chat":
            c = conn.execute("SELECT title FROM conversations WHERE id = ?", (r["scope_id"],)).fetchone()
            if c:
                label = c["title"]
        elif r["scope_kind"] == "workflow_node":
            wf = conn.execute("SELECT name, nodes_json FROM workflows WHERE id = ?", (r["scope_id"],)).fetchone()
            if wf:
                node_title = r["node_id"]
                for node in parse_json(wf["nodes_json"], []):
                    if isinstance(node, dict) and node.get("id") == r["node_id"]:
                        node_title = (node.get("data") or {}).get("title") or node_title
                        break
                label = f"{wf['name']} / {node_title}"
        grants.append({
            "botId": r["bot_id"],
            "scopeKind": r["scope_kind"],
            "scopeId": r["scope_id"],
            "nodeId": r["node_id"],
            "grantId": r["grant_id"],
            "scopeLabel": label,
            "createdAt": r["created_at"],
            "updatedAt": r["updated_at"],
        })
    return grants


def _row_to_bot(conn: sqlite3.Connection, row: sqlite3.Row, *, include_details: bool = False) -> dict[str, Any]:
    chats = _bot_chats_for(conn, row["id"])
    primary = next((c["conversationId"] for c in chats if c["isPrimary"]), None)
    result: dict[str, Any] = {
        "id": row["id"],
        "name": row["name"],
        "avatar": row["avatar"],
        "purpose": _safe_read_soul_preview(row["id"]),
        "sourceKind": row["source_kind"],
        "agentId": row["agent_id"],
        "workflowId": row["workflow_id"],
        "modelId": row["model_id"],
        "reasoningEffort": row["reasoning_effort"],
        "memoryEnabled": bool(row["memory_enabled"]),
        "revision": int(row["revision"]),
        "soulHash": row["soul_hash"],
        "memoryHash": row["memory_hash"],
        "state": row["state"],
        "primaryConversationId": primary,
        "chats": chats,
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }
    if include_details:
        result["impacts"] = _bot_impacts(conn, row["id"])
        result["memoryGrants"] = _bot_memory_grants(conn, row["id"])
    return result


def list_bots(*, include_archived: bool = True) -> list[dict[str, Any]]:
    with db_read() as conn:
        query = "SELECT * FROM bots"
        if not include_archived:
            query += " WHERE state = 'active'"
        query += " ORDER BY (state = 'archived') ASC, updated_at DESC, created_at DESC"
        rows = conn.execute(query).fetchall()
        return [_row_to_bot(conn, row, include_details=False) for row in rows]


def get_bot(bot_id: str, *, transaction: sqlite3.Connection | None = None) -> dict[str, Any]:
    with (db_read() if transaction is None else nullcontext(transaction)) as conn:
        row = conn.execute("SELECT * FROM bots WHERE id = ?", (bot_id,)).fetchone()
        if not row:
            raise LookupError(f"Bot 不存在: {bot_id}")
        return _row_to_bot(conn, row, include_details=True)


def _check_group_name_conflicts(conn: sqlite3.Connection, bot_id: str, new_name: str) -> None:
    norm = new_name.strip().casefold()
    if norm in RESERVED_BOT_NAMES:
        raise ValueError("Bot 名称不能使用 everyone 或 所有人")
    groups = conn.execute(
        """SELECT gm.group_conversation_id, c.title
           FROM bot_group_members gm
           JOIN conversations c ON c.id = gm.group_conversation_id
           WHERE gm.bot_id = ?""",
        (bot_id,),
    ).fetchall()
    conflicts: list[str] = []
    for grp in groups:
        others = conn.execute(
            """SELECT gm.bot_id, b.name, gm.fallback_snapshot_json
               FROM bot_group_members gm
               LEFT JOIN bots b ON b.id = gm.bot_id
               WHERE gm.group_conversation_id = ? AND gm.bot_id != ?""",
            (grp["group_conversation_id"], bot_id),
        ).fetchall()
        for other in others:
            other_name = other["name"]
            if not other_name and other["fallback_snapshot_json"]:
                other_name = parse_json(other["fallback_snapshot_json"], {}).get("name")
            if other_name and other_name.strip().casefold() == norm:
                conflicts.append(grp["title"])
                break
    if conflicts:
        joined = "、".join(conflicts)
        raise ValueError(f"名称与所在群聊成员冲突（冲突群聊：{joined}），请更换名称")


def create_bot(
    *,
    name: str,
    avatar: str = "penguin",
    purpose: str = "",
    agent_id: str | None = None,
    workflow_id: str | None = None,
    workflow_revision: int | None = None,
    model_id: str | None = None,
    reasoning_effort: str | None = None,
    approval_mode: str = "ask",
    bound_path: str | None = None,
    transaction: sqlite3.Connection | None = None,
    legacy_use_conv_id: bool = False,
) -> dict[str, Any]:
    trimmed_name = (name or "").strip()
    if not 1 <= len(trimmed_name) <= 100:
        raise ValueError("Bot 名称需为 1 至 100 个字符")
    avatar = validate_avatar(avatar or "penguin")
    normalized_soul = bot_files.validate_content("soul", purpose or "", check_secrets=False)
    if approval_mode not in ("ask", "auto", "full"):
        raise ValueError("Invalid approval mode")

    if bool(agent_id) == bool(workflow_id):
        raise ValueError("Bot 必须且仅能指定一位 Agent 或一个已保存编排")

    if workflow_id:
        if model_id or reasoning_effort:
            raise ValueError("请在编排节点设置模型与推理强度")
        if workflow_revision is None:
            raise ValueError("请仅选择一个已保存的编排版本")
        source_kind = "workflow"
    else:
        if workflow_revision is not None:
            raise ValueError("请选择一位 Agent")
        source_kind = "agent"

    bot_id = new_bot_id()
    now = int(time.time() * 1000)
    conv: dict[str, Any] | None = None
    created_files_dir = False
    try:
        with (db_tx() if transaction is None else nullcontext(transaction)) as db:
            if transaction is None:
                db.execute("BEGIN IMMEDIATE")
            published_wf_id: str | None = None
            if source_kind == "workflow":
                assert workflow_id is not None and workflow_revision is not None
                wf = workflows.get_workflow(workflow_id, transaction=db)
                published = workflows.publish_bot_workflow(db, wf, workflow_revision, trimmed_name)
                published_wf_id = published["id"]
                referenced = workflows.collect_agents(published, transaction=db)
                conv_mode, conv_agent_ids = workflow_conversation_roster(db, referenced)
            else:
                assert agent_id is not None
                if not db.execute("SELECT 1 FROM agents WHERE id = ?", (agent_id,)).fetchone():
                    raise ValueError(f"Agent 不存在: {agent_id}")
                conv_mode, conv_agent_ids = "single", [agent_id]

            launch: dict[str, str] = {"approvalMode": approval_mode}

            conv = create_conversation(
                mode=conv_mode,
                agent_ids=conv_agent_ids,
                title=trimmed_name,
                bound_path=bound_path,
                workflow_id=published_wf_id,
                transaction=db,
                is_bot=True,
                bot_profile={"avatar": avatar, "purpose": normalized_soul},
                bot_launch=launch,
            )

            if legacy_use_conv_id:
                bot_id = conv["id"]

            db.execute(
                """INSERT INTO bots(
                    id, name, avatar, source_kind, agent_id, workflow_id,
                    model_id, reasoning_effort, memory_enabled, revision,
                    soul_hash, memory_hash, state, created_at, updated_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, 1, 1, '', '', 'pending', ?, ?)""",
                (
                    bot_id,
                    trimmed_name,
                    avatar,
                    source_kind,
                    agent_id if source_kind == "agent" else None,
                    published_wf_id,
                    (model_id or "").strip() or None if source_kind == "agent" else None,
                    (reasoning_effort or "").strip() or None if source_kind == "agent" else None,
                    now,
                    now,
                ),
            )

            soul_hash, memory_hash = bot_files.seed_bot_files(bot_id, soul_content=normalized_soul, memory_content="")
            created_files_dir = True

            db.execute(
                "INSERT INTO bot_chats(conversation_id, bot_id, is_primary, created_at) VALUES(?, ?, 1, ?)",
                (conv["id"], bot_id, now),
            )
            db.execute(
                "UPDATE bots SET soul_hash = ?, memory_hash = ?, state = 'active', updated_at = ? WHERE id = ?",
                (soul_hash, memory_hash, now, bot_id),
            )
            bot_detail = get_bot(bot_id, transaction=db)
            conv_enriched = {
                **conv,
                "botId": bot_id,
                "isPrimaryBotChat": True,
                "botProfile": {"avatar": avatar, "purpose": normalized_soul},
            }
            return {
                "bot": bot_detail,
                "conversation": conv_enriched,
                "botId": bot_id,
                "primaryConversationId": conv["id"],
            }
    except Exception:
        if conv is not None:
            with suppress(OSError, ValueError):
                (get_workspaces_root(conv["workspaceMode"]) / conv["id"]).rmdir()
        if created_files_dir:
            import shutil
            from app.config import get_bots_root
            with suppress(OSError):
                shutil.rmtree(get_bots_root() / bot_id, ignore_errors=True)
        raise


_UNSET = object()


def update_bot(
    bot_id: str,
    *,
    expected_revision: int,
    agent_id: str | None = None,
    name: str | None = None,
    avatar: str | None = None,
    model_id: Any = _UNSET,
    reasoning_effort: Any = _UNSET,
    memory_enabled: bool | None = None,
    state: str | None = None,
) -> dict[str, Any]:
    with bot_files.get_bot_lock(bot_id):
        with db_tx() as conn:
            bot_files.recover_pending_file_op(conn, bot_id)
            row = conn.execute("SELECT * FROM bots WHERE id = ?", (bot_id,)).fetchone()
            if not row:
                raise LookupError(f"Bot 不存在: {bot_id}")
            current_rev = int(row["revision"])
            if expected_revision != current_rev:
                raise bot_files.BotRevisionConflictError(
                    f"版本冲突：当前版本为 {current_rev}，请先刷新后再保存",
                    current_revision=current_rev,
                )

            next_name = row["name"]
            if name is not None:
                trimmed = name.strip()
                if not 1 <= len(trimmed) <= 100:
                    raise ValueError("Bot 名称需为 1 至 100 个字符")
                if trimmed.casefold() != row["name"].strip().casefold() or trimmed != row["name"]:
                    _check_group_name_conflicts(conn, bot_id, trimmed)
                next_name = trimmed

            next_avatar = row["avatar"]
            if avatar is not None:
                next_avatar = validate_avatar(avatar)

            next_model = row["model_id"]
            next_effort = row["reasoning_effort"]
            next_agent = row["agent_id"]
            if agent_id is not None and agent_id != next_agent:
                if row["source_kind"] != "agent":
                    raise ValueError("编排型 Bot 请在编排节点中切换智能体")
                if not conn.execute("SELECT 1 FROM agents WHERE id = ?", (agent_id,)).fetchone():
                    raise ValueError("目标智能体不存在")
                # Keep inherited settings with the old agent in existing chats.
                if next_model or next_effort:
                    chats = conn.execute(
                        """SELECT c.id, c.agent_ids, c.runtime_overrides_json FROM conversations c
                           JOIN bot_chats bc ON bc.conversation_id = c.id WHERE bc.bot_id = ?""",
                        (bot_id,),
                    ).fetchall()
                    for chat in chats:
                        if parse_json(chat["agent_ids"], []) != [next_agent]:
                            continue
                        overrides = parse_json(chat["runtime_overrides_json"], {}) or {}
                        entry = overrides.setdefault("agents", {}).setdefault(next_agent, {})
                        if next_model:
                            entry.setdefault("modelId", next_model)
                        if next_effort:
                            entry.setdefault("reasoningEffort", next_effort)
                        conn.execute("UPDATE conversations SET runtime_overrides_json = ? WHERE id = ?",
                                     (json.dumps(overrides), chat["id"]))
                next_agent = agent_id
                next_model = next_effort = None
            if model_id is not _UNSET or reasoning_effort is not _UNSET:
                if row["source_kind"] == "workflow":
                    raise ValueError("编排型 Bot 请在编排节点中设置模型与推理强度")
                if model_id is not _UNSET:
                    next_model = str(model_id).strip() if model_id is not None and str(model_id).strip() else None
                if reasoning_effort is not _UNSET:
                    next_effort = str(reasoning_effort).strip() if reasoning_effort is not None and str(reasoning_effort).strip() else None

            next_mem_enabled = int(row["memory_enabled"])
            if memory_enabled is not None:
                next_mem_enabled = 1 if memory_enabled else 0

            next_state = row["state"]
            if state is not None:
                if state not in ("active", "archived"):
                    raise ValueError("Bot 状态仅支持 active 或 archived")
                next_state = state

            now = int(time.time() * 1000)
            next_rev = current_rev + 1
            conn.execute(
                """UPDATE bots SET
                    name = ?, avatar = ?, agent_id = ?, model_id = ?, reasoning_effort = ?,
                    memory_enabled = ?, state = ?, revision = ?, updated_at = ?
                   WHERE id = ? AND revision = ?""",
                (next_name, next_avatar, next_agent, next_model, next_effort, next_mem_enabled, next_state, next_rev, now, bot_id, current_rev),
            )
            if state is not None:
                # Keep primary chat archived flag aligned with Bot archived state
                conn.execute(
                    """UPDATE conversations SET archived = ?, updated_at = ?
                       WHERE id IN (SELECT conversation_id FROM bot_chats WHERE bot_id = ? AND is_primary = 1)""",
                    (1 if next_state == "archived" else 0, now, bot_id),
                )
            return get_bot(bot_id, transaction=conn)


def create_bot_chat(
    bot_id: str,
    *,
    title: str | None = None,
    bound_path: str | None = None,
    approval_mode: str = "ask",
) -> dict[str, Any]:
    if approval_mode not in ("ask", "auto", "full"):
        raise ValueError("Invalid approval mode")
    with db_tx() as conn:
        bot = conn.execute("SELECT * FROM bots WHERE id = ?", (bot_id,)).fetchone()
        if not bot:
            raise LookupError(f"Bot 不存在: {bot_id}")
        if bot["state"] != "active":
            raise ValueError("Bot 已归档或未就绪，请先恢复后再开启新聊天")

        if bot["source_kind"] == "workflow":
            if not bot["workflow_id"]:
                raise ValueError("该编排型 Bot 的工作流副本已不可用")
            wf = workflows.get_workflow(bot["workflow_id"], transaction=conn)
            referenced = workflows.collect_agents(wf, transaction=conn)
            mode, agent_ids = workflow_conversation_roster(conn, referenced)
        else:
            if not bot["agent_id"]:
                raise ValueError("该 Bot 的关联 Agent 已不可用")
            mode, agent_ids = "single", [bot["agent_id"]]

        existing_count = conn.execute("SELECT COUNT(*) FROM bot_chats WHERE bot_id = ?", (bot_id,)).fetchone()[0]
        chat_title = (title or "").strip() or f"新聊天 {existing_count}"
        if len(chat_title) > 100:
            raise ValueError("聊天标题不能超过 100 个字符")

        now = int(time.time() * 1000)
        conv = create_conversation(
            mode=mode,
            agent_ids=agent_ids,
            title=chat_title,
            bound_path=bound_path,
            workflow_id=bot["workflow_id"],
            transaction=conn,
            is_bot=True,
            bot_profile={"avatar": bot["avatar"], "purpose": _safe_read_soul_preview(bot_id)},
            bot_launch={"approvalMode": approval_mode},
        )
        conn.execute(
            "INSERT INTO bot_chats(conversation_id, bot_id, is_primary, created_at) VALUES(?, ?, 0, ?)",
            (conv["id"], bot_id, now),
        )
        return enrich_conversation_dict(conn, conv)


def get_bot_file(bot_id: str, kind: bot_files.FileKind) -> dict[str, Any]:
    with db_tx() as conn:
        revision, content, digest = bot_files.sync_external_edit_if_needed(conn, bot_id, kind)
    result: dict[str, Any] = {
        "botId": bot_id,
        "kind": kind,
        "content": content,
        "hash": digest,
        "revision": revision,
    }
    if kind == "memory":
        result["entries"] = bot_files.parse_memory_entries(content)
    return result


def update_bot_file(
    bot_id: str,
    kind: bot_files.FileKind,
    content: str,
    expected_revision: int,
) -> dict[str, Any]:
    with db_tx() as conn:
        res = bot_files.commit_managed_file(
            conn,
            bot_id,
            kind,
            content,
            expected_revision,
            check_secrets=(kind == "memory"),
        )
    if kind == "memory":
        res["entries"] = bot_files.parse_memory_entries(res["content"])
    return res


def _verify_grant_scope(conn: sqlite3.Connection, bot_id: str, scope_kind: str, scope_id: str, node_id: str) -> None:
    if scope_kind == "group_chat":
        if node_id != "":
            raise PermissionError("群聊授权的 nodeId 必须为空")
        member = conn.execute(
            """SELECT 1 FROM bot_group_members gm
               JOIN conversations c ON c.id = gm.group_conversation_id
               WHERE gm.group_conversation_id = ? AND gm.bot_id = ? AND c.is_bot = 1""",
            (scope_id, bot_id),
        ).fetchone()
        if not member:
            raise PermissionError("该 Bot 不是指定群聊的成员，无法修改授权")
        return
    if scope_kind == "workflow_node":
        if not node_id.strip():
            raise PermissionError("工作流节点授权必须提供有效的 nodeId")
        wf = conn.execute("SELECT nodes_json FROM workflows WHERE id = ?", (scope_id,)).fetchone()
        if not wf:
            raise PermissionError("指定的工作流不存在")
        nodes = parse_json(wf["nodes_json"], [])
        target_node = next(
            (n for n in nodes if isinstance(n, dict) and n.get("id") == node_id and (n.get("data") or {}).get("kind") == "bot"),
            None,
        )
        if not target_node:
            raise PermissionError("指定的工作流节点不存在或不是 Bot 节点")
        ref_bot_id = (target_node.get("data") or {}).get("botId")
        if ref_bot_id == bot_id:
            return
        # Or the node references a bot group containing this bot
        in_group = conn.execute(
            "SELECT 1 FROM bot_group_members WHERE group_conversation_id = ? AND bot_id = ?",
            (ref_bot_id, bot_id),
        ).fetchone()
        if not in_group:
            raise PermissionError("指定的工作流节点未引用该 Bot")
        return
    raise PermissionError("不支持的授权范围类型")


def set_bot_memory_grant(
    bot_id: str,
    *,
    scope_kind: str,
    scope_id: str,
    node_id: str = "",
    allowed: bool,
) -> dict[str, Any]:
    with db_tx() as conn:
        bot = conn.execute("SELECT id FROM bots WHERE id = ?", (bot_id,)).fetchone()
        if not bot:
            raise LookupError(f"Bot 不存在: {bot_id}")
        _verify_grant_scope(conn, bot_id, scope_kind, scope_id, node_id)
        now = int(time.time() * 1000)
        if allowed:
            new_grant_id = f"bmg_{uuid4().hex[:16]}"
            conn.execute(
                """INSERT INTO bot_memory_grants(bot_id, scope_kind, scope_id, node_id, grant_id, created_at, updated_at)
                   VALUES(?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(bot_id, scope_kind, scope_id, node_id) DO UPDATE SET updated_at = excluded.updated_at""",
                (bot_id, scope_kind, scope_id, node_id, new_grant_id, now, now),
            )
        else:
            conn.execute(
                """DELETE FROM bot_memory_grants
                   WHERE bot_id = ? AND scope_kind = ? AND scope_id = ? AND node_id = ?""",
                (bot_id, scope_kind, scope_id, node_id),
            )
        grants = _bot_memory_grants(conn, bot_id)
    return {
        "botId": bot_id,
        "scopeKind": scope_kind,
        "scopeId": scope_id,
        "nodeId": node_id,
        "allowed": allowed,
        "grants": grants,
    }


def list_scope_memory_grants(scope_kind: str, scope_id: str, node_id: str = "") -> list[dict[str, Any]]:
    with db_read() as conn:
        rows = conn.execute(
            """SELECT bot_id, scope_kind, scope_id, node_id, grant_id, created_at, updated_at
               FROM bot_memory_grants
               WHERE scope_kind = ? AND scope_id = ? AND node_id = ?""",
            (scope_kind, scope_id, node_id),
        ).fetchall()
    return [
        {
            "botId": r["bot_id"],
            "scopeKind": r["scope_kind"],
            "scopeId": r["scope_id"],
            "nodeId": r["node_id"],
            "grantId": r["grant_id"],
            "createdAt": r["created_at"],
            "updatedAt": r["updated_at"],
        }
        for r in rows
    ]


def revoke_workflow_node_grants(conn: sqlite3.Connection, workflow_id: str, node_id: str) -> None:
    conn.execute(
        "DELETE FROM bot_memory_grants WHERE scope_kind = 'workflow_node' AND scope_id = ? AND node_id = ?",
        (workflow_id, node_id),
    )


def build_live_bot_group(conn: sqlite3.Connection, group_conversation_id: str, legacy_group: dict | None = None) -> dict[str, Any] | None:
    rows = conn.execute(
        """SELECT gm.bot_id, gm.position, gm.fallback_snapshot_json,
                  b.id AS live_id, b.name, b.avatar, b.source_kind, b.agent_id,
                  b.workflow_id, b.model_id, b.reasoning_effort, b.state, b.memory_enabled,
                  EXISTS(
                      SELECT 1 FROM bot_memory_grants g
                      WHERE g.bot_id = gm.bot_id AND g.scope_kind = 'group_chat'
                        AND g.scope_id = gm.group_conversation_id AND g.node_id = ''
                  ) AS has_grant
           FROM bot_group_members gm
           LEFT JOIN bots b ON b.id = gm.bot_id
           WHERE gm.group_conversation_id = ?
           ORDER BY gm.position ASC""",
        (group_conversation_id,),
    ).fetchall()
    if not rows:
        return legacy_group
    default_bot_id = legacy_group.get("defaultBotId") if isinstance(legacy_group, dict) else None
    members: list[dict[str, Any]] = []
    for r in rows:
        if r["live_id"]:
            agent_id = r["agent_id"]
            if not agent_id and r["workflow_id"]:
                # Derive first agent for display/compatibility
                primary_chat = conn.execute(
                    """SELECT c.agent_ids FROM bot_chats bc JOIN conversations c ON c.id = bc.conversation_id
                       WHERE bc.bot_id = ? AND bc.is_primary = 1 LIMIT 1""",
                    (r["live_id"],),
                ).fetchone()
                ids = parse_json(primary_chat["agent_ids"], []) if primary_chat else []
                agent_id = ids[0] if ids else "ag_orchestrator"
            member: dict[str, Any] = {
                "id": r["live_id"],
                "name": r["name"],
                "avatar": r["avatar"],
                "purpose": _safe_read_soul_preview(r["live_id"]),
                "agentId": agent_id or "",
                "workflowId": r["workflow_id"],
                "state": r["state"],
                "missing": False,
                "memoryGranted": bool(r["has_grant"]),
            }
            if r["model_id"]:
                member["modelId"] = r["model_id"]
            if r["reasoning_effort"]:
                member["reasoningEffort"] = r["reasoning_effort"]
            members.append(member)
        else:
            snap = parse_json(r["fallback_snapshot_json"], {}) if r["fallback_snapshot_json"] else {}
            members.append({
                "id": r["bot_id"],
                "name": snap.get("name") or r["bot_id"],
                "avatar": snap.get("avatar") or "penguin",
                "purpose": snap.get("purpose") or "",
                "agentId": snap.get("agentId") or "",
                "workflowId": snap.get("workflowId"),
                "state": "corrupted",
                "missing": True,
                "memoryGranted": False,
            })
    return {"members": members, "defaultBotId": default_bot_id}


def enrich_conversation_dict(conn: sqlite3.Connection, conv: dict[str, Any]) -> dict[str, Any]:
    if not conv.get("isBot"):
        return conv
    cid = conv["id"]
    chat = conn.execute(
        """SELECT bc.bot_id, bc.is_primary, b.name, b.avatar, b.state
           FROM bot_chats bc JOIN bots b ON b.id = bc.bot_id
           WHERE bc.conversation_id = ?""",
        (cid,),
    ).fetchone()
    if chat:
        return {
            **conv,
            "botId": chat["bot_id"],
            "isPrimaryBotChat": bool(chat["is_primary"]),
            "botProfile": {
                "avatar": chat["avatar"],
                "purpose": _safe_read_soul_preview(chat["bot_id"]),
            },
        }
    if conv.get("botGroup") is not None or conn.execute(
        "SELECT 1 FROM bot_group_members WHERE group_conversation_id = ? LIMIT 1", (cid,)
    ).fetchone():
        live_group = build_live_bot_group(conn, cid, conv.get("botGroup"))
        return {**conv, "botGroup": live_group}
    return conv


def update_bot_group_settings(
    group_conversation_id: str,
    *,
    default_bot_id: Any = _UNSET,
) -> dict[str, Any]:
    with db_tx() as conn:
        row = conn.execute("SELECT * FROM conversations WHERE id = ? AND is_bot = 1", (group_conversation_id,)).fetchone()
        if not row:
            raise LookupError("群聊不存在")
        legacy = parse_json(row["bot_group_json"], None)
        live = build_live_bot_group(conn, group_conversation_id, legacy)
        if not live:
            raise ValueError("该会话不是 Bot 群聊")
        if default_bot_id is not _UNSET:
            member_ids = [m["id"] for m in live["members"]]
            if default_bot_id is not None and default_bot_id not in member_ids:
                raise ValueError("默认回复者必须是群成员")
            updated_group = {**live, "defaultBotId": default_bot_id}
            conn.execute(
                "UPDATE conversations SET bot_group_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(updated_group, ensure_ascii=False), int(time.time() * 1000), group_conversation_id),
            )
        ws = conn.execute("SELECT mode, bound_path FROM workspaces WHERE conversation_id = ?", (group_conversation_id,)).fetchone()
        fresh = conn.execute("SELECT * FROM conversations WHERE id = ?", (group_conversation_id,)).fetchone()
        conv = row_to_conversation(fresh, ws["mode"] if ws else "sandbox", ws["bound_path"] if ws else None)
        return enrich_conversation_dict(conn, conv)


def is_primary_bot_chat(conn: sqlite3.Connection, conversation_id: str) -> bool:
    row = conn.execute(
        "SELECT is_primary FROM bot_chats WHERE conversation_id = ?", (conversation_id,)
    ).fetchone()
    return bool(row and row["is_primary"])
