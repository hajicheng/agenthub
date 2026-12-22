from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Literal

from app.config import PIN_LIMIT_PER_CONVERSATION, containing_checkout, get_workspaces_root
from app.db.client import (
    db_read,
    db_tx,
    row_to_agent,
    row_to_conversation,
    row_to_message,
    row_to_workspace,
)
from app.ids import new_conversation_id, new_message_id, new_workspace_id
from app.services.deploy_command_service import handle_deploy_command, parse_deploy_command
from app.services.event_bus import event_bus
from app.services.pending_stores import pending_dispatch_plans
from app.services.platform import IS_WINDOWS
from app.services.workspace_utils import is_path_safe


def _rm_dir_with_retry(target: str) -> None:
    if not os.path.exists(target):
        return
    for attempt in range(3):
        try:
            shutil.rmtree(target, ignore_errors=False)
            return
        except OSError:
            if attempt == 2:
                shutil.rmtree(target, ignore_errors=True)
                return
            time.sleep(0.1 * (3**attempt))


def _with_workspace_meta(conn, conv_row) -> dict[str, Any]:
    from app.services.bot_service import enrich_conversation_dict

    ws = conn.execute(
        "SELECT mode, bound_path FROM workspaces WHERE conversation_id = ?", (conv_row["id"],)
    ).fetchone()
    conv = row_to_conversation(
        conv_row,
        ws_mode=ws["mode"] if ws else "sandbox",
        ws_bound_path=ws["bound_path"] if ws else None,
    )
    return enrich_conversation_dict(conn, conv)


def workflow_conversation_roster(
    conn: sqlite3.Connection, agent_ids: list[str],
) -> tuple[str, list[str]]:
    roster = list(dict.fromkeys(agent_ids)) or ["ag_orchestrator"]
    if len(roster) == 1:
        return "single", roster
    placeholders = ",".join("?" for _ in roster)
    lead = conn.execute(
        f"SELECT 1 FROM agents WHERE is_orchestrator=1 AND id IN ({placeholders}) LIMIT 1", roster,
    ).fetchone()
    return "group", roster if lead else ["ag_orchestrator", *roster]


def _workspace_binding(bound_path: str | None) -> tuple[str, str | None]:
    workspace_mode = "sandbox"
    resolved_bound_path: str | None = None
    if bound_path and bound_path.strip():
        raw = bound_path.strip()
        if IS_WINDOWS and not re.match(r"^([A-Za-z]:[\\/]|\\\\)", raw):
            raise ValueError(
                f"boundPath must start with a drive letter (e.g. D:\\projects\\foo) on Windows: {raw}"
            )
        if not os.path.isabs(raw):
            raise ValueError("boundPath must be absolute")
        candidate = os.path.abspath(raw)
        if not os.path.exists(candidate):
            raise ValueError(f"Path does not exist: {candidate}")
        if not os.path.isdir(candidate):
            raise ValueError(f"Not a directory: {candidate}")
        if not (os.access(candidate, os.R_OK) and os.access(candidate, os.W_OK)):
            raise ValueError(f"Not readable/writable: {candidate}")
        if not is_path_safe(candidate):
            raise ValueError(f"Path is not allowed (system / sensitive directory): {candidate}")
        workspace_mode = "local"
        resolved_bound_path = candidate

    return workspace_mode, resolved_bound_path


def _sandbox_for_switch(ws: sqlite3.Row) -> str:
    previous = Path(ws["root_path"])
    if not previous.is_absolute() or previous.resolve() != previous or previous.name != ws["conversation_id"]:
        raise ValueError("会话工作目录路径异常")
    if previous.is_dir() and not containing_checkout(previous.parent):
        return str(previous)
    root = get_workspaces_root()
    target = root / previous.name
    if target.exists() or target.is_symlink():
        raise ValueError("目标沙箱目录已存在，无法安全切换")
    root.mkdir(parents=True, exist_ok=True)
    # Older local conversations kept their managed uploads under the app checkout.
    with tempfile.TemporaryDirectory(dir=root) as stage:
        folder = Path(stage) / previous.name
        if previous.is_dir():
            shutil.copytree(previous, folder, symlinks=True)
        else:
            folder.mkdir(mode=0o700)
        folder.rename(target)
    return str(target)


async def switch_workspace(conversation_id: str, bound_path: str | None, confirmed: bool) -> dict[str, Any]:
    from app.services.external_sessions import external_sessions

    if bound_path is not None and not bound_path.strip():
        raise ValueError("请选择有效的本地目录")
    mode, path = _workspace_binding(bound_path)
    with db_tx() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone()
        ws = conn.execute("SELECT * FROM workspaces WHERE conversation_id=?", (conversation_id,)).fetchone()
        if not row or not ws:
            raise ValueError("会话不存在")
        if (ws["mode"], ws["bound_path"]) == (mode, path):
            return _with_workspace_meta(conn, row)
        _check_workflows_settled(conn, conversation_id)
        busy = conn.execute("""
            SELECT 1 FROM agent_runs WHERE conversation_id=? AND (status IN ('queued','running') OR state='paused')
            UNION ALL SELECT 1 FROM background_tasks WHERE conversation_id=? AND status IN ('running','input_required')
            UNION ALL SELECT 1 FROM run_message_queue WHERE conversation_id=? AND status IN ('queued','sending','paused')
            LIMIT 1
        """, (conversation_id,) * 3).fetchone()
        if busy:
            raise RuntimeError("请先结束当前会话的任务并处理排队消息，再切换工作目录")
        if not confirmed and conn.execute("SELECT 1 FROM messages WHERE conversation_id=? LIMIT 1",
                                          (conversation_id,)).fetchone():
            raise RuntimeError("会话已有消息，请确认后再切换工作目录")
        root = _sandbox_for_switch(ws) if mode == "sandbox" else ws["root_path"]
        conn.execute("UPDATE workspaces SET mode=?, bound_path=?, root_path=? WHERE conversation_id=?",
                     (mode, path, root, conversation_id))
        conn.execute("DELETE FROM provider_sessions WHERE conversation_id=?", (conversation_id,))
        conn.execute("DELETE FROM tool_approval_grants WHERE conversation_id=?", (conversation_id,))
        conn.execute("UPDATE conversations SET updated_at=? WHERE id=?", (int(time.time() * 1000), conversation_id))
        updated = conn.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone()
        result = _with_workspace_meta(conn, updated)
    await external_sessions.close(conversation_id)
    return result


def create_conversation(
    *,
    mode: str,
    agent_ids: list[str],
    title: str | None = None,
    bound_path: str | None = None,
    transaction: sqlite3.Connection | None = None,
    workflow_id: str | None = None,
    is_bot: bool = False,
    bot_profile: dict[str, str] | None = None,
    bot_launch: dict[str, str] | None = None,
    bot_group: dict | None = None,
) -> dict[str, Any]:
    if not agent_ids:
        raise ValueError("At least one agent is required")
    if mode == "single" and len(agent_ids) != 1:
        raise ValueError("Single conversation requires exactly one agent")
    if mode == "group" and not bot_group and len(set(agent_ids)) < 2:
        raise ValueError("Group conversation requires at least two agents")

    placeholders = ",".join("?" for _ in agent_ids)
    with (db_read() if transaction is None else nullcontext(transaction)) as conn:
        agent_rows = conn.execute(
            f"SELECT * FROM agents WHERE id IN ({placeholders})", agent_ids
        ).fetchall()
    if len(agent_rows) != len(set(agent_ids)):
        found = {r["id"] for r in agent_rows}
        missing = [aid for aid in agent_ids if aid not in found]
        raise ValueError(f"Agents not found: {', '.join(missing)}")
    if mode == "group" and not bot_group and sum(bool(row["is_orchestrator"]) for row in agent_rows) != 1:
        raise ValueError("群聊需要选择一位主 Agent（Orchestrator）")

    workspace_mode, resolved_bound_path = _workspace_binding(bound_path)

    now = int(time.time() * 1000)
    conv_id = new_conversation_id()
    ws_id = new_workspace_id()
    root_path = str(get_workspaces_root(workspace_mode) / conv_id)

    names = [r["name"] for r in agent_rows]
    final_title = title if title else (f"与 {names[0]} 的对话" if len(names) == 1 else " / ".join(names))
    launch = dict(bot_launch or {})
    policy = launch.pop("approvalMode", "ask")
    write_policy = "auto" if policy == "full" else "review"
    overrides = normalize_runtime_overrides({"agents": {agent_ids[0]: launch}}) if launch else {}

    with (db_tx() if transaction is None else nullcontext(transaction)) as conn:
        conn.execute(
            """INSERT INTO conversations (
                id, title, mode, agent_ids, pinned_message_ids, bookmarked_message_ids,
                archived, pinned_at, fs_write_approval_mode, created_at, updated_at, workflow_id, is_bot,
                bot_profile_json, approval_mode, runtime_overrides_json, bot_group_json
            ) VALUES (?, ?, ?, ?, '[]', '[]', 0, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (conv_id, final_title, mode, json.dumps(agent_ids), write_policy, now, now, workflow_id, is_bot,
             json.dumps(bot_profile, ensure_ascii=False) if bot_profile else None, policy, json.dumps(overrides),
             json.dumps(bot_group, ensure_ascii=False) if bot_group else None),
        )
        conn.execute(
            """INSERT INTO workspaces (
                id, conversation_id, root_path, mode, bound_path, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)""",
            (ws_id, conv_id, root_path, workspace_mode, resolved_bound_path, now),
        )
        os.makedirs(root_path, mode=0o700, exist_ok=False)

    return {
        "id": conv_id,
        "title": final_title,
        "mode": mode,
        "agentIds": agent_ids,
        "pinnedMessageIds": [],
        "bookmarkedMessageIds": [],
        "archived": False,
        "pinnedAt": None,
        "fsWriteApprovalMode": write_policy,
        "approvalMode": policy,
        "botProfile": bot_profile,
        "botGroup": bot_group,
        "runtimeOverrides": overrides,
        "runTokenBudget": None,
        "createdAt": now,
        "updatedAt": now,
        "workspaceMode": workspace_mode,
        "workspaceBoundPath": resolved_bound_path,
        "workflowId": workflow_id,
        "isBot": is_bot,
    }


def list_conversations() -> list[dict[str, Any]]:
    from app.services.bot_service import enrich_conversation_dict

    with db_read() as conn:
        rows = conn.execute(
            """SELECT c.*, w.mode AS ws_mode, w.bound_path AS ws_bound_path
               FROM conversations c
               LEFT JOIN workspaces w ON w.conversation_id = c.id
               ORDER BY (c.pinned_at IS NULL) ASC, c.pinned_at DESC, c.updated_at DESC"""
        ).fetchall()
        return [
            enrich_conversation_dict(
                conn,
                row_to_conversation(
                    r,
                    ws_mode=r["ws_mode"] or "sandbox",
                    ws_bound_path=r["ws_bound_path"],
                ),
            )
            for r in rows
        ]


def get_conversation(conversation_id: str) -> dict[str, Any] | None:
    with db_read() as conn:
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        return _with_workspace_meta(conn, row) if row else None


def _check_workflows_settled(conn: sqlite3.Connection, conversation_id: str) -> None:
    active = conn.execute("""SELECT 1 FROM workflow_runs WHERE conversation_id=? AND status IN
        ('queued','running','waiting_approval','paused') LIMIT 1""", (conversation_id,)).fetchone()
    if active:
        raise RuntimeError("Stop active workflows before changing conversation history")


async def delete_conversation(conversation_id: str) -> None:
    from app.runner.agent_runner import agent_runner
    from app.services.bot_service import is_primary_bot_chat

    with db_read() as conn:
        if is_primary_bot_chat(conn, conversation_id):
            raise PermissionError("Bot 主聊天不能直接删除，请使用清空消息或归档 Bot")
        _check_workflows_settled(conn, conversation_id)
        active_runs = conn.execute(
            """SELECT id FROM agent_runs WHERE conversation_id = ? AND status = 'running'
               ORDER BY parent_run_id IS NOT NULL""",
            (conversation_id,),
        ).fetchall()
    for run in active_runs:
        agent_runner.abort(run["id"])
    await agent_runner.wait_for_prior_finalizing(conversation_id, trigger="withdraw")
    from app.services.external_sessions import external_sessions
    await external_sessions.close(conversation_id)
    from app.services.background_task_service import background_task_service
    for task in background_task_service.list(conversation_id, active_only=True):
        await background_task_service.cancel(conversation_id, task["id"])
    with db_tx() as conn:
        _check_workflows_settled(conn, conversation_id)
        ws = conn.execute(
            "SELECT root_path FROM workspaces WHERE conversation_id = ?", (conversation_id,)
        ).fetchone()
        conn.execute(
            "DELETE FROM bot_memory_grants WHERE scope_kind = 'group_chat' AND scope_id = ?",
            (conversation_id,),
        )
        cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
        if cur.rowcount == 0:
            raise ValueError(f"Conversation not found: {conversation_id}")
    if ws:
        _rm_dir_with_retry(ws["root_path"])


def rename_conversation(conversation_id: str, title: str) -> dict[str, Any]:
    trimmed = title.strip()
    if not trimmed:
        raise ValueError("Title cannot be empty")
    if len(trimmed) > 100:
        raise ValueError("Title too long (max 100)")
    now = int(time.time() * 1000)
    with db_tx() as conn:
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if not row:
            raise ValueError(f"Conversation not found: {conversation_id}")
        conn.execute(
            "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
            (trimmed, now, conversation_id),
        )
        updated = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        return _with_workspace_meta(conn, updated)


def switch_bot_chat_agent(conversation_id: str, agent_id: str) -> dict[str, Any]:
    with db_tx() as conn:
        conn.execute("BEGIN IMMEDIATE")
        chat = conn.execute(
            """SELECT c.* FROM conversations c JOIN bot_chats bc ON bc.conversation_id = c.id
               JOIN bots b ON b.id = bc.bot_id WHERE c.id = ? AND c.mode = 'single'
               AND b.source_kind = 'agent' AND b.state = 'active'""", (conversation_id,),
        ).fetchone()
        if not chat:
            raise ValueError("仅可切换启用中的智能体型 Bot 私聊")
        if not conn.execute("SELECT 1 FROM agents WHERE id = ?", (agent_id,)).fetchone():
            raise ValueError("目标智能体不存在")
        _check_workflows_settled(conn, conversation_id)
        if conn.execute(
            """SELECT 1 FROM agent_runs WHERE conversation_id = ? AND (status IN ('queued','running') OR state='paused')
               UNION ALL SELECT 1 FROM run_message_queue WHERE conversation_id = ? AND status IN ('queued','sending','paused')
               LIMIT 1""", (conversation_id, conversation_id),
        ).fetchone():
            raise RuntimeError("请先结束当前任务和排队消息，再切换智能体")
        conn.execute("UPDATE conversations SET agent_ids = ?, updated_at = ? WHERE id = ?",
                     (json.dumps([agent_id]), int(time.time() * 1000), conversation_id))
        updated = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        return _with_workspace_meta(conn, updated)


def add_agents_to_conversation(conversation_id: str, agent_ids: list[str]) -> dict[str, Any]:
    with db_tx() as conn:
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if not row:
            raise ValueError(f"Conversation not found: {conversation_id}")
        placeholders = ",".join("?" for _ in agent_ids)
        if row["is_bot"]:
            raise ValueError("Bot 会话不能直接添加 Agent，请使用 Bot 群聊")
        found_rows = conn.execute(
            f"SELECT id FROM agents WHERE id IN ({placeholders})", agent_ids
        ).fetchall()
        found = {r["id"] for r in found_rows}
        missing = [aid for aid in agent_ids if aid not in found]
        if missing:
            raise ValueError(f"Agents not found: {', '.join(missing)}")
        existing = json.loads(row["agent_ids"] or "[]")
        merged = list(dict.fromkeys(existing + agent_ids))
        new_mode = "group" if len(merged) >= 2 else "single"
        if new_mode == "group":
            _resolve_responder({"mode": new_mode, "agentIds": merged})
        now = int(time.time() * 1000)
        conn.execute(
            "UPDATE conversations SET agent_ids = ?, mode = ?, updated_at = ? WHERE id = ?",
            (json.dumps(merged), new_mode, now, conversation_id),
        )
        updated = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        return _with_workspace_meta(conn, updated)


def set_conversation_approval_mode(conversation_id: str, mode: str) -> dict[str, Any]:
    if mode not in ("ask", "auto", "full"):
        raise ValueError("Invalid approval mode")
    now = int(time.time() * 1000)
    with db_tx() as conn:
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if not row:
            raise ValueError(f"Conversation not found: {conversation_id}")
        conn.execute(
            "UPDATE conversations SET approval_mode = ?, fs_write_approval_mode = ?, updated_at = ? WHERE id = ?",
            (mode, "auto" if mode == "full" else "review", now, conversation_id),
        )
        updated = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        return _with_workspace_meta(conn, updated)


def _normalize_override_entry(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValueError("Invalid runtime override entry")
    unknown = set(raw.keys()) - {"modelId", "reasoningEffort"}
    if unknown:
        raise ValueError(f"Unsupported runtime override keys: {', '.join(sorted(unknown))}")
    entry: dict[str, str] = {}
    if raw.get("modelId") is not None:
        if not isinstance(raw["modelId"], str):
            raise ValueError("modelId must be a string or null")
        model_id = raw["modelId"].strip()
        if len(model_id) > 200:
            raise ValueError("modelId exceeds 200 characters")
        if model_id:
            entry["modelId"] = model_id
    if raw.get("reasoningEffort") is not None:
        if not isinstance(raw["reasoningEffort"], str):
            raise ValueError("reasoningEffort must be a string or null")
        effort = raw["reasoningEffort"].strip()
        if len(effort) > 64:
            raise ValueError("reasoningEffort exceeds 64 characters")
        if effort:
            entry["reasoningEffort"] = effort
    return entry


def normalize_runtime_overrides(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("runtimeOverrides must be an object or null")
    unknown = set(raw.keys()) - {"agents", "workflowNodes"}
    if unknown:
        raise ValueError(f"Unsupported runtimeOverrides sections: {', '.join(sorted(unknown))}")
    cleaned: dict[str, Any] = {}
    if raw.get("agents") is not None:
        if not isinstance(raw["agents"], dict):
            raise ValueError("runtimeOverrides.agents must be an object")
        agents_map: dict[str, dict[str, str]] = {}
        for agent_id, item in raw["agents"].items():
            if not isinstance(agent_id, str) or not agent_id.strip():
                raise ValueError("Invalid agentId key in runtimeOverrides.agents")
            if item is None:
                continue
            entry = _normalize_override_entry(item)
            if entry:
                agents_map[agent_id.strip()] = entry
        if agents_map:
            cleaned["agents"] = agents_map
    if raw.get("workflowNodes") is not None:
        if not isinstance(raw["workflowNodes"], dict):
            raise ValueError("runtimeOverrides.workflowNodes must be an object")
        wf_map: dict[str, dict[str, dict[str, str]]] = {}
        for wf_id, nodes in raw["workflowNodes"].items():
            if not isinstance(wf_id, str) or not wf_id.strip():
                raise ValueError("Invalid workflowId key in runtimeOverrides.workflowNodes")
            if nodes is None:
                continue
            if not isinstance(nodes, dict):
                raise ValueError("workflowNodes entry must be an object")
            node_map: dict[str, dict[str, str]] = {}
            for node_id, item in nodes.items():
                if not isinstance(node_id, str) or not node_id.strip():
                    raise ValueError("Invalid nodeId key in runtimeOverrides.workflowNodes")
                if item is None:
                    continue
                entry = _normalize_override_entry(item)
                if entry:
                    node_map[node_id.strip()] = entry
            if node_map:
                wf_map[wf_id.strip()] = node_map
        if wf_map:
            cleaned["workflowNodes"] = wf_map
    return cleaned


def set_conversation_runtime_overrides(conversation_id: str, raw_overrides: Any) -> dict[str, Any]:
    cleaned = normalize_runtime_overrides(raw_overrides)
    with db_tx() as conn:
        changed = conn.execute(
            "UPDATE conversations SET runtime_overrides_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(cleaned, ensure_ascii=False), int(time.time() * 1000), conversation_id),
        ).rowcount
        if not changed:
            raise ValueError(f"Conversation not found: {conversation_id}")
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        return _with_workspace_meta(conn, row)


def set_conversation_run_token_budget(conversation_id: str, budget: int | None) -> dict[str, Any]:
    if budget is not None and (type(budget) is not int or not 1 <= budget <= 2_147_483_647):
        raise ValueError("runTokenBudget must be a positive integer or null")
    with db_tx() as conn:
        changed = conn.execute(
            "UPDATE conversations SET run_token_budget = ?, updated_at = ? WHERE id = ?",
            (budget, int(time.time() * 1000), conversation_id),
        ).rowcount
        if not changed:
            raise ValueError("Conversation not found")
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        return _with_workspace_meta(conn, row)


def toggle_pin_conversation(conversation_id: str) -> dict[str, Any]:
    with db_tx() as conn:
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if not row:
            raise ValueError(f"Conversation not found: {conversation_id}")
        next_pinned = None if row["pinned_at"] else int(time.time() * 1000)
        conn.execute(
            "UPDATE conversations SET pinned_at = ? WHERE id = ?", (next_pinned, conversation_id)
        )
        updated = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        return _with_workspace_meta(conn, updated)


def toggle_archive_conversation(conversation_id: str) -> dict[str, Any]:
    with db_tx() as conn:
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if not row:
            raise ValueError(f"Conversation not found: {conversation_id}")
        next_archived = 0 if row["archived"] else 1
        now = int(time.time() * 1000)
        conn.execute(
            "UPDATE conversations SET archived = ?, updated_at = ? WHERE id = ?", (next_archived, now, conversation_id)
        )
        primary_link = conn.execute(
            "SELECT bot_id FROM bot_chats WHERE conversation_id = ? AND is_primary = 1", (conversation_id,)
        ).fetchone()
        if primary_link:
            conn.execute(
                "UPDATE bots SET state = ?, revision = revision + 1, updated_at = ? WHERE id = ?",
                ("archived" if next_archived else "active", now, primary_link["bot_id"]),
            )
        updated = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        return _with_workspace_meta(conn, updated)


def list_messages_snapshot(conversation_id: str) -> dict[str, Any]:
    event_id = event_bus.last_event_id()
    with db_read() as conn:
        rows = conn.execute(
            """SELECT m.*, r.parent_run_id FROM messages m
            LEFT JOIN agent_runs r ON r.id = m.run_id
            WHERE m.conversation_id = ? ORDER BY m.created_at ASC""",
            (conversation_id,),
        ).fetchall()
    return {"messages": [row_to_message(r) for r in rows], "eventId": event_id}


def list_messages(conversation_id: str) -> list[dict[str, Any]]:
    return list_messages_snapshot(conversation_id)["messages"]


def clear_conversation_history(conversation_id: str) -> dict[str, Any]:
    with db_tx() as conn:
        _check_workflows_settled(conn, conversation_id)
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if not row:
            raise ValueError(f"Conversation not found: {conversation_id}")
        active = conn.execute(
            "SELECT 1 FROM agent_runs WHERE conversation_id = ? AND status IN ('queued', 'running') LIMIT 1",
            (conversation_id,),
        ).fetchone()
        if active:
            raise RuntimeError("Cannot clear conversation history while agent runs are active")

        msg_cnt = conn.execute(
            "SELECT COUNT(*) AS n FROM messages WHERE conversation_id = ?", (conversation_id,)
        ).fetchone()["n"]
        run_cnt = conn.execute(
            "SELECT COUNT(*) AS n FROM agent_runs WHERE conversation_id = ?", (conversation_id,)
        ).fetchone()["n"]
        sum_cnt = conn.execute(
            "SELECT COUNT(*) AS n FROM conversation_context_summaries WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()["n"]

        now = int(time.time() * 1000)
        conn.execute("DELETE FROM conversation_context_summaries WHERE conversation_id = ?", (conversation_id,))
        conn.execute("DELETE FROM provider_sessions WHERE conversation_id = ?", (conversation_id,))
        conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conversation_id,))
        conn.execute("DELETE FROM agent_runs WHERE conversation_id = ?", (conversation_id,))
        conn.execute(
            "UPDATE conversations SET pinned_message_ids = '[]', bookmarked_message_ids = '[]', updated_at = ? WHERE id = ?",
            (now, conversation_id),
        )
        updated = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        conv = _with_workspace_meta(conn, updated)
    return {
        "conversation": conv,
        "deletedMessageCount": msg_cnt,
        "deletedRunCount": run_cnt,
        "deletedSummaryCount": sum_cnt,
    }


def toggle_bookmarked_message(conversation_id: str, message_id: str) -> dict[str, Any]:
    with db_tx() as conn:
        conv = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if not conv:
            raise ValueError(f"Conversation not found: {conversation_id}")
        msg = conn.execute(
            "SELECT 1 FROM messages WHERE id = ? AND conversation_id = ?", (message_id, conversation_id)
        ).fetchone()
        if not msg:
            raise ValueError(f"Message not found in conversation: {message_id}")
        current = json.loads(conv["bookmarked_message_ids"] or "[]")
        is_bm = message_id in current
        nxt = [i for i in current if i != message_id] if is_bm else current + [message_id]
        conn.execute(
            "UPDATE conversations SET bookmarked_message_ids = ?, updated_at = ? WHERE id = ?",
            (json.dumps(nxt), int(time.time() * 1000), conversation_id),
        )
    return {"bookmarkedMessageIds": nxt, "bookmarked": not is_bm}


def toggle_pinned_message(conversation_id: str, message_id: str) -> dict[str, Any]:
    with db_tx() as conn:
        conv = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if not conv:
            raise ValueError(f"Conversation not found: {conversation_id}")
        msg = conn.execute(
            "SELECT 1 FROM messages WHERE id = ? AND conversation_id = ?", (message_id, conversation_id)
        ).fetchone()
        if not msg:
            raise ValueError(f"Message not found in conversation: {message_id}")
        current = json.loads(conv["pinned_message_ids"] or "[]")
        is_pin = message_id in current
        if not is_pin and len(current) >= PIN_LIMIT_PER_CONVERSATION:
            raise ValueError("PIN_LIMIT_EXCEEDED")
        nxt = [i for i in current if i != message_id] if is_pin else current + [message_id]
        conn.execute(
            "UPDATE conversations SET pinned_message_ids = ? WHERE id = ?",
            (json.dumps(nxt), conversation_id),
        )
    return {"pinnedMessageIds": nxt, "pinned": not is_pin}


def _resolve_responder(conv: dict[str, Any]) -> str:
    if conv["mode"] == "single":
        return conv["agentIds"][0]
    placeholders = ",".join("?" for _ in conv["agentIds"])
    with db_read() as conn:
        leads = conn.execute(
            f"SELECT id FROM agents WHERE is_orchestrator = 1 AND id IN ({placeholders})",
            conv["agentIds"],
        ).fetchall()
    if len(leads) != 1:
        raise ValueError("群聊需要一位主 Agent，请在群成员中加入 Orchestrator")
    return leads[0]["id"]


def _resolve_mentioned_agents(
    conn: sqlite3.Connection, conv: dict[str, Any], content: str, explicit_ids: list[str] | None = None,
) -> list[str]:
    if explicit_ids:
        ids = list(dict.fromkeys(explicit_ids))
        known = {row["id"] for row in conn.execute("SELECT id FROM agents")}
        if not known.issuperset(ids):
            raise ValueError("指定的 Agent 不存在")
        return ids

    if "@" not in content:
        return []
    # Quoted selections are context, not instructions to change the recipient.
    body = re.sub(r"<quoted_selection\b[^>]*>.*?</quoted_selection>", " ", content, flags=re.S)
    members = set(conv["agentIds"])
    candidates = sorted(
        conn.execute("SELECT id, name FROM agents WHERE name != ''"),
        key=lambda row: (row["id"] not in members, -len(row["name"]), row["id"]),
    )
    found: dict[str, None] = {}
    end = 0
    for match in re.finditer(r"(?<!\S)@", body):
        if match.start() < end:
            continue
        for row in candidates:
            name = row["name"]
            stop = match.end() + len(name)
            if body[match.end():stop].lower() != name.lower():
                continue
            if stop < len(body) and not re.match(r"""[\s,.!?;:，。！？；：、…（）()【】\[\]{}<>《》“”‘’"']""", body[stop]):
                continue
            found[row["id"]] = None
            end = stop
            break
    return list(found)


def insert_user_message(conn: sqlite3.Connection, message: dict[str, Any]) -> None:
    conn.execute(
        """INSERT INTO messages (
            id, conversation_id, role, agent_id, parts, status,
            parent_message_id, mentioned_agent_ids, run_id, usage, created_at
        ) VALUES (?, ?, 'user', NULL, ?, 'complete', ?, ?, NULL, NULL, ?)""",
        (message["id"], message["conversationId"], json.dumps(message["parts"], ensure_ascii=False),
         message["parentMessageId"], json.dumps(message.get("mentionedAgentIds") or []), message["createdAt"]),
    )
    conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?",
                 (message["createdAt"], message["conversationId"]))


def publish_user_message(message: dict[str, Any]) -> None:
    event_bus.publish({
        "type": "message.added", "conversationId": message["conversationId"],
        "timestamp": message["createdAt"], "message": message,
    })


async def send_message(
    *,
    conversation_id: str,
    content: str = "",
    parent_message_id: str | None = None,
    attachment_ids: list[str] | None = None,
    dispatch_mode: Literal["workflow", "chat"] | None = None,
    mentioned_agent_ids: list[str] | None = None,
) -> dict[str, Any]:
    conv = get_conversation(conversation_id)
    if not conv:
        raise ValueError(f"Conversation not found: {conversation_id}")

    now = int(time.time() * 1000)
    message_id = new_message_id()
    parts: list[dict[str, Any]] = []
    if content and content.strip():
        parts.append({"type": "text", "content": content})

    if attachment_ids:
        placeholders = ",".join("?" for _ in attachment_ids)
        with db_read() as conn:
            att_rows = conn.execute(
                f"SELECT * FROM attachments WHERE id IN ({placeholders})", attachment_ids
            ).fetchall()
        for r in att_rows:
            if r["conversation_id"] != conversation_id:
                continue
            parts.append(
                {
                    "type": "image_attachment" if r["kind"] == "image" else "file_attachment",
                    "attachmentId": r["id"],
                    "fileName": r["file_name"],
                    "size": r["size"],
                    "mimeType": r["mime_type"],
                }
            )

    deploy_intent = (
        parse_deploy_command(content)
        if len(parts) == 1 and not parent_message_id and not attachment_ids
        else None
    )
    from app.workflow.triggers import handle_workflow_command, parse_workflow_command

    workflow_intent = (
        parse_workflow_command(content, bound_workflow_id=conv["workflowId"])
        if deploy_intent is None and len(parts) == 1 and not parent_message_id and not attachment_ids
        else None
    )
    responder = None
    workflow_input = None
    mentions: list[str] = []
    members = []
    direct_bot_member = None
    if conv.get("botGroup") and deploy_intent is None and workflow_intent is None:
        from app.services.bot_groups import audience, validate_and_resolve_group_recipients
        selected_members = audience(conv["botGroup"], content, mentioned_agent_ids)
        members = validate_and_resolve_group_recipients(
            selected_members, conversation_id=conversation_id, trigger_message_id=message_id
        )
        mentions = [m.bot_id for m in members]
    elif deploy_intent is None and workflow_intent is None:
        with db_read() as conn:
            mentions = _resolve_mentioned_agents(conn, conv, content, mentioned_agent_ids)
        if mentions:
            responder = mentions[0]
        elif dispatch_mode == "workflow" and not conv["workflowId"]:
            raise ValueError("当前会话未绑定工作流，无法按编排执行")
        elif conv["workflowId"] and dispatch_mode != "chat":
            attachments = [part for part in parts if "attachmentId" in part]
            if not parts:
                raise ValueError("必须提供消息内容或当前会话的有效附件")
            text = content if content.strip() else "请处理以下附件：" + ", ".join(
                part["fileName"] for part in attachments
            )
            workflow_intent = {"target": conv["workflowId"], "inputText": text}
            workflow_input = {
                "text": text,
                "triggerMessageId": message_id,
                "attachmentIds": [part["attachmentId"] for part in attachments],
                "parentMessageId": parent_message_id,
            }
        else:
            responder = _resolve_responder(conv)
        if conv.get("botId") and not mentions:
            from app.services import bot_groups, bot_identity

            conv_overrides = conv.get("runtimeOverrides") or {}
            agent_override = (conv_overrides.get("agents") or {}).get(responder) if responder and isinstance(conv_overrides, dict) else None
            with db_tx() as conn:
                resolved_ctx = bot_identity.resolve_bot_identity(
                    conn,
                    bot_id=conv["botId"],
                    entry_kind="direct_chat",
                    conversation_id=conversation_id,
                    trigger_message_id=message_id,
                    chat_overrides=agent_override if isinstance(agent_override, dict) else None,
                    persist_audit=True,
                )
            direct_bot_member = bot_groups.execution_identity(resolved_ctx.to_snapshot_dict())
            if resolved_ctx.agent_id and not workflow_intent:
                responder = resolved_ctx.agent_id
    msg_record = {
        "id": message_id,
        "conversationId": conversation_id,
        "role": "user",
        "agentId": None,
        "parts": parts,
        "status": "complete",
        "parentMessageId": parent_message_id,
        "mentionedAgentIds": mentions,
        "runId": None,
        "usage": None,
        "createdAt": now,
    }

    if workflow_input is None:
        with db_tx() as conn:
            insert_user_message(conn, msg_record)
        publish_user_message(msg_record)

    if deploy_intent is not None:
        deploy = handle_deploy_command(
            conversation_id=conversation_id,
            artifact_id=deploy_intent.get("artifactId"),
            after_created_at=now,
        )
        return {"messageId": message_id, "runIds": [], "messages": [deploy["message"]], "deploy": deploy}

    if workflow_intent is not None:
        wf_res = handle_workflow_command(
            conversation_id=conversation_id,
            target=workflow_intent["target"],
            input_text=workflow_intent["inputText"],
            input_data=workflow_input,
            trigger_message=msg_record if workflow_input is not None else None,
            after_created_at=now,
            bot_member=direct_bot_member,
        )
        return {"messageId": message_id, "runIds": [], "messages": [wf_res["message"]], "workflow": wf_res}

    from app.runner.agent_runner import agent_runner

    if members:
        from app.services.bot_groups import dispatch_members
        return {"messageId": message_id, "runIds": dispatch_members(members, msg_record)}

    assert responder is not None
    run_id = agent_runner.start_run(
        agent_id=responder,
        conversation_id=conversation_id,
        trigger_message_id=message_id,
        bot_member=direct_bot_member,
    )
    return {"messageId": message_id, "runIds": [run_id]}


def persist_dispatch_feedback(conn, conversation_id: str, feedback: str) -> dict[str, Any]:
    now = int(time.time() * 1000)
    message_id = new_message_id()
    parts = [{"type": "text", "content": feedback}]
    msg = {
        "id": message_id,
        "conversationId": conversation_id,
        "role": "user",
        "agentId": None,
        "parts": parts,
        "status": "complete",
        "parentMessageId": None,
        "mentionedAgentIds": [],
        "runId": None,
        "usage": None,
        "createdAt": now,
    }
    conn.execute(
        """INSERT INTO messages (id, conversation_id, role, parts, status, created_at)
           VALUES (?, ?, 'user', ?, 'complete', ?)""",
        (message_id, conversation_id, json.dumps(parts, ensure_ascii=False), now),
    )
    conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conversation_id))
    return msg


def revise_dispatch_plan(*, conversation_id: str, plan_id: str, feedback: str) -> tuple[bool, str | None]:
    pending = pending_dispatch_plans.get(plan_id)
    if not pending or pending["conversationId"] != conversation_id:
        return False, "Pending dispatch plan not found"
    with db_tx() as conn:
        msg = persist_dispatch_feedback(conn, conversation_id, feedback)
    event_bus.publish(
        {
            "type": "message.added",
            "conversationId": conversation_id,
            "timestamp": msg["createdAt"],
            "message": msg,
        }
    )
    ok = pending_dispatch_plans.revise(plan_id, feedback)
    return (True, None) if ok else (False, "Failed to revise pending dispatch plan")


async def withdraw_latest_user_message(conversation_id: str, message_id: str) -> dict[str, Any]:
    with db_read() as conn:
        _check_workflows_settled(conn, conversation_id)
        msg_row = conn.execute(
            "SELECT * FROM messages WHERE id = ? AND conversation_id = ?",
            (message_id, conversation_id),
        ).fetchone()
        if not msg_row:
            raise ValueError(f"Message not found: {message_id}")
        if msg_row["role"] != "user":
            raise ValueError("Only user messages can be withdrawn")
        latest_user = conn.execute(
            "SELECT id FROM messages WHERE conversation_id = ? AND role = 'user' ORDER BY created_at DESC LIMIT 1",
            (conversation_id,),
        ).fetchone()
        if not latest_user or latest_user["id"] != message_id:
            raise ValueError("Only the latest user message can be withdrawn")
        running = conn.execute(
            "SELECT id FROM agent_runs WHERE conversation_id = ? AND started_at >= ? AND status = 'running'",
            (conversation_id, msg_row["created_at"]),
        ).fetchall()

    if running:
        from app.runner.agent_runner import agent_runner
        for r in running:
            agent_runner.abort(r["id"])
    from app.runner.agent_runner import agent_runner
    await agent_runner.wait_for_prior_finalizing(conversation_id, trigger="withdraw")

    with db_tx() as conn:
        _check_workflows_settled(conn, conversation_id)
        msgs = conn.execute(
            """SELECT * FROM messages m WHERE conversation_id = ? AND created_at >= ?
               AND NOT EXISTS (SELECT 1 FROM workflow_node_runs n WHERE n.agent_run_id=m.run_id)
               AND NOT EXISTS (SELECT 1 FROM workflow_runs r WHERE r.id=m.run_id)""",
            (conversation_id, msg_row["created_at"]),
        ).fetchall()
        msg_ids = [r["id"] for r in msgs]
        art_ids: set[str] = set()
        for r in msgs:
            for p in json.loads(r["parts"] or "[]"):
                if p.get("type") == "artifact_ref" and p.get("artifactId"):
                    art_ids.add(p["artifactId"])
        runs = conn.execute(
            """SELECT id FROM agent_runs WHERE conversation_id = ? AND started_at >= ?
               AND COALESCE(request_id,'') NOT LIKE 'workflow:%'""",
            (conversation_id, msg_row["created_at"]),
        ).fetchall()
        run_ids = [r["id"] for r in runs]

        if msg_ids:
            ph = ",".join("?" for _ in msg_ids)
            conn.execute(f"""DELETE FROM conversation_context_summaries WHERE conversation_id=?
                             AND covered_until_message_id IN ({ph})""", (conversation_id, *msg_ids))
            conn.execute(f"DELETE FROM messages WHERE id IN ({ph})", msg_ids)
            conn.execute("""DELETE FROM provider_sessions WHERE conversation_id = ?
                            AND (session_scope_key='conversation' OR session_scope_key LIKE 'bot:%')""",
                         (conversation_id,))
        if art_ids:
            ph = ",".join("?" for _ in art_ids)
            conn.execute(f"DELETE FROM artifacts WHERE id IN ({ph})", list(art_ids))
        if run_ids:
            ph = ",".join("?" for _ in run_ids)
            conn.execute(f"DELETE FROM agent_runs WHERE id IN ({ph})", run_ids)

    event_bus.publish(
        {
            "type": "message.removed",
            "conversationId": conversation_id,
            "timestamp": int(time.time() * 1000),
            "messageIds": msg_ids,
            "artifactIds": list(art_ids),
        }
    )
    return {"deletedMessageIds": msg_ids, "deletedArtifactIds": list(art_ids)}


async def regenerate_latest_response(conversation_id: str) -> dict[str, Any]:
    conv = get_conversation(conversation_id)
    if not conv:
        raise ValueError(f"Conversation not found: {conversation_id}")

    with db_read() as conn:
        _check_workflows_settled(conn, conversation_id)
        latest_user_row = conn.execute(
            "SELECT * FROM messages WHERE conversation_id = ? AND role = 'user' ORDER BY created_at DESC LIMIT 1",
            (conversation_id,),
        ).fetchone()
    if not latest_user_row:
        raise ValueError("No user message to regenerate from")
    latest_user = row_to_message(latest_user_row)

    direct_bot_member = None
    with db_read() as conn:
        target = latest_user["mentionedAgentIds"][:1]
        if conv.get("botGroup"):
            from app.services.bot_groups import audience, validate_and_resolve_group_recipients
            selected_members = audience(conv["botGroup"], "", latest_user["mentionedAgentIds"])
            members = validate_and_resolve_group_recipients(
                selected_members, conversation_id=conversation_id, trigger_message_id=latest_user["id"]
            )
        else:
            responder = _resolve_mentioned_agents(conn, conv, "", target)[0] if target else _resolve_responder(conv)
        running = conn.execute(
            "SELECT id FROM agent_runs WHERE conversation_id = ? AND started_at > ? AND status = 'running'",
            (conversation_id, latest_user["createdAt"]),
        ).fetchall()
    if conv.get("botId") and not conv.get("botGroup") and not target:
        from app.services import bot_groups, bot_identity

        conv_overrides = conv.get("runtimeOverrides") or {}
        agent_override = (conv_overrides.get("agents") or {}).get(responder) if isinstance(conv_overrides, dict) else None
        with db_tx() as conn:
            resolved_ctx = bot_identity.resolve_bot_identity(
                conn,
                bot_id=conv["botId"],
                entry_kind="direct_chat",
                conversation_id=conversation_id,
                trigger_message_id=latest_user["id"],
                chat_overrides=agent_override if isinstance(agent_override, dict) else None,
                persist_audit=True,
            )
        direct_bot_member = bot_groups.execution_identity(resolved_ctx.to_snapshot_dict())
        if resolved_ctx.agent_id:
            responder = resolved_ctx.agent_id
    if running:
        from app.runner.agent_runner import agent_runner
        for r in running:
            agent_runner.abort(r["id"])
    from app.runner.agent_runner import agent_runner
    await agent_runner.wait_for_prior_finalizing(conversation_id, trigger="regenerate")

    with db_tx() as conn:
        _check_workflows_settled(conn, conversation_id)
        from app.services.run_rollback import capture_snapshot
        rollback_snapshot = capture_snapshot(conn, conversation_id)
        msgs = conn.execute(
            """SELECT * FROM messages m WHERE conversation_id = ? AND created_at > ?
               AND NOT EXISTS (SELECT 1 FROM workflow_node_runs n WHERE n.agent_run_id=m.run_id)
               AND NOT EXISTS (SELECT 1 FROM workflow_runs r WHERE r.id=m.run_id)""",
            (conversation_id, latest_user["createdAt"]),
        ).fetchall()
        msg_ids = [r["id"] for r in msgs]
        art_ids: set[str] = set()
        for r in msgs:
            for p in json.loads(r["parts"] or "[]"):
                if p.get("type") == "artifact_ref" and p.get("artifactId"):
                    art_ids.add(p["artifactId"])
        runs = conn.execute(
            """SELECT id FROM agent_runs WHERE conversation_id = ? AND started_at > ?
               AND COALESCE(request_id,'') NOT LIKE 'workflow:%'""",
            (conversation_id, latest_user["createdAt"]),
        ).fetchall()
        run_ids = [r["id"] for r in runs]

        if msg_ids:
            ph = ",".join("?" for _ in msg_ids)
            conn.execute(f"""DELETE FROM conversation_context_summaries WHERE conversation_id=?
                             AND covered_until_message_id IN ({ph})""", (conversation_id, *msg_ids))
            conn.execute(f"DELETE FROM messages WHERE id IN ({ph})", msg_ids)
            conn.execute("""DELETE FROM provider_sessions WHERE conversation_id = ?
                            AND (session_scope_key='conversation' OR session_scope_key LIKE 'bot:%')""",
                         (conversation_id,))
        if art_ids:
            ph = ",".join("?" for _ in art_ids)
            conn.execute(f"DELETE FROM artifacts WHERE id IN ({ph})", list(art_ids))
        if run_ids:
            ph = ",".join("?" for _ in run_ids)
            conn.execute(f"DELETE FROM agent_runs WHERE id IN ({ph})", run_ids)

    event_bus.publish(
        {
            "type": "message.removed",
            "conversationId": conversation_id,
            "timestamp": int(time.time() * 1000),
            "messageIds": msg_ids,
            "artifactIds": list(art_ids),
        }
    )

    from app.runner.agent_runner import agent_runner

    if conv.get("botGroup"):
        from app.services.bot_groups import dispatch_members
        new_runs = dispatch_members(members, latest_user, rollback_snapshot)
    else:
        new_runs = [agent_runner.start_run(
            agent_id=responder, conversation_id=conversation_id,
            trigger_message_id=latest_user["id"], rollback_snapshot=rollback_snapshot,
            bot_member=direct_bot_member,
        )]
    return {
        "deletedMessageIds": msg_ids,
        "deletedArtifactIds": list(art_ids),
        "triggerMessageId": latest_user["id"],
        "runIds": new_runs,
    }


async def edit_and_resend_latest_user_message(
    conversation_id: str, message_id: str, new_content: str
) -> dict[str, Any]:
    trimmed = new_content.strip()
    if not trimmed:
        raise ValueError("Content cannot be empty")
    with db_read() as conn:
        _check_workflows_settled(conn, conversation_id)
        orig_row = conn.execute(
            "SELECT * FROM messages WHERE id = ? AND conversation_id = ?",
            (message_id, conversation_id),
        ).fetchone()
    if not orig_row:
        raise ValueError(f"Message not found: {message_id}")
    orig = row_to_message(orig_row)
    if orig["role"] != "user":
        raise ValueError("Only user messages can be edited")

    att_ids = [
        p["attachmentId"]
        for p in orig["parts"]
        if p.get("type") in ("image_attachment", "file_attachment") and p.get("attachmentId")
    ]
    conv = get_conversation(conversation_id)
    if not conv:
        raise ValueError(f"Conversation not found: {conversation_id}")
    with db_read() as conn:
        if conv.get("botGroup"):
            from app.services.bot_groups import audience, validate_and_resolve_group_recipients
            recipients = audience(conv["botGroup"], trimmed)
            resolved_recips = validate_and_resolve_group_recipients(recipients, conversation_id=conversation_id)
            mentions = [m.bot_id for m in resolved_recips]
        else:
            mentions = _resolve_mentioned_agents(conn, conv, trimmed)
        was_chat = not orig["mentionedAgentIds"] and conn.execute(
            """SELECT 1 FROM agent_runs WHERE conversation_id=? AND trigger_message_id=?
               AND parent_run_id IS NULL AND COALESCE(request_id,'') NOT LIKE 'workflow:%' LIMIT 1""",
            (conversation_id, message_id),
        ).fetchone() is not None
    if not mentions and (was_chat or not conv["workflowId"]):
        responder = _resolve_responder(conv)
        if conv.get("botId"):
            from app.services import bot_identity
            conv_overrides = conv.get("runtimeOverrides") or {}
            agent_override = (conv_overrides.get("agents") or {}).get(responder) if isinstance(conv_overrides, dict) else None
            with db_tx() as conn:
                bot_identity.resolve_bot_identity(
                    conn,
                    bot_id=conv["botId"],
                    entry_kind="direct_chat",
                    conversation_id=conversation_id,
                    chat_overrides=agent_override if isinstance(agent_override, dict) else None,
                    persist_audit=False,
                )
    elif not mentions and conv.get("workflowId") and not was_chat:
        from app.workflow import repository as wf_repo
        from app.workflow.graph_validator import Graph, Plan
        with db_read() as conn:
            wf = wf_repo.get_workflow(conv["workflowId"], transaction=conn)
            agents = {r[0] for r in conn.execute("SELECT id FROM agents")}
            Plan(Graph.model_validate(wf), agents, workflow_id=conv["workflowId"],
                 workflow_loader=lambda wid: wf_repo.get_workflow(wid, transaction=conn))
        if conv.get("botId"):
            from app.services import bot_identity
            with db_tx() as conn:
                bot_identity.resolve_bot_identity(
                    conn,
                    bot_id=conv["botId"],
                    entry_kind="direct_chat",
                    conversation_id=conversation_id,
                    persist_audit=False,
                )
    from app.runner.agent_runner import agent_runner
    with db_read() as conn:
        running = conn.execute("SELECT id FROM agent_runs WHERE conversation_id = ? AND state IN ('running', 'waiting_signal', 'sleeping', 'paused')",
                               (conversation_id,)).fetchall()
    for run in running:
        agent_runner.abort(run["id"])
    await agent_runner.wait_for_prior_finalizing(conversation_id, trigger="edit")
    from app.services.run_rollback import capture_snapshot, publish_restored, restore_snapshot
    with db_read() as conn:
        rollback_snapshot = capture_snapshot(conn, conversation_id)
    withdrawn = await withdraw_latest_user_message(conversation_id, message_id)
    try:
        sent = await send_message(
            conversation_id=conversation_id,
            content=trimmed,
            parent_message_id=orig["parentMessageId"],
            attachment_ids=att_ids or None,
            dispatch_mode="chat" if was_chat else None,
            mentioned_agent_ids=mentions,
        )
    except Exception:
        with db_tx() as conn:
            restored = restore_snapshot(conn, conversation_id, None, rollback_snapshot)
        publish_restored(conversation_id, restored)
        raise
    with db_tx() as conn:
        for run_id in sent["runIds"]:
            conn.execute("UPDATE agent_runs SET rollback_snapshot_json = ? WHERE id = ?",
                         (json.dumps(rollback_snapshot, ensure_ascii=False), run_id))
        new_row = conn.execute("SELECT * FROM messages WHERE id = ?", (sent["messageId"],)).fetchone()
    if not new_row:
        raise ValueError("New message disappeared after insert")
    return {
        **withdrawn,
        "newMessage": row_to_message(new_row),
        "runIds": sent["runIds"],
        "messages": sent.get("messages"),
        "workflow": sent.get("workflow"),
    }
