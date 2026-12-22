"""Read-only preflight, backup/restore, and idempotent migration from legacy Bot conversations."""
from __future__ import annotations

import json
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from app.config import get_bots_root
from app.services import bot_files


def _parse_json_strict(raw: str | None) -> tuple[bool, Any]:
    if raw is None or raw == "":
        return True, None
    try:
        return True, json.loads(raw)
    except Exception:
        return False, None


def _is_valid_group_payload(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    members = payload.get("members")
    if not isinstance(members, list) or len(members) == 0:
        return False
    return all(isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"].strip() for m in members)


def preflight_bot_migration(conn: sqlite3.Connection) -> dict[str, Any]:
    """Inspect existing conversations and workflow references without mutating state."""
    convs = conn.execute("SELECT * FROM conversations ORDER BY created_at ASC, rowid ASC").fetchall()
    existing_agents = {r[0] for r in conn.execute("SELECT id FROM agents").fetchall()}
    existing_workflows = {r[0] for r in conn.execute("SELECT id FROM workflows").fetchall()}

    ordinary: list[str] = []
    bots: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []
    corrupted: list[dict[str, Any]] = []

    bot_by_conv: dict[str, dict[str, Any]] = {}

    for row in convs:
        cid = row["id"]
        if not row["is_bot"]:
            ordinary.append(cid)
            continue

        # Already bound as an additional (non-primary) chat of a standalone bot?
        chat_link = conn.execute(
            "SELECT bot_id, is_primary FROM bot_chats WHERE conversation_id = ?", (cid,)
        ).fetchone()
        if chat_link and not chat_link["is_primary"]:
            continue

        group_ok, group_data = _parse_json_strict(row["bot_group_json"])
        if row["bot_group_json"] is not None and str(row["bot_group_json"]).strip() != "":
            if group_ok and _is_valid_group_payload(group_data):
                groups.append({
                    "conversationId": cid,
                    "title": row["title"],
                    "members": group_data["members"],
                    "defaultBotId": group_data.get("defaultBotId"),
                    "archived": bool(row["archived"]),
                })
            else:
                corrupted.append({
                    "conversationId": cid,
                    "title": row["title"],
                    "reason": "bot_group_json 格式损坏或缺少有效成员列表",
                })
            continue

        profile_ok, profile_data = _parse_json_strict(row["bot_profile_json"])
        if not profile_ok or (profile_data is not None and not isinstance(profile_data, dict)):
            corrupted.append({
                "conversationId": cid,
                "title": row["title"],
                "reason": "bot_profile_json 格式损坏",
            })
            continue
        profile_data = profile_data or {}

        agents_ok, agent_ids = _parse_json_strict(row["agent_ids"])
        if not agents_ok or not isinstance(agent_ids, list):
            corrupted.append({
                "conversationId": cid,
                "title": row["title"],
                "reason": "agent_ids 格式损坏",
            })
            continue

        overrides_ok, overrides = _parse_json_strict(row["runtime_overrides_json"] if "runtime_overrides_json" in row.keys() else "{}")
        if not overrides_ok or not isinstance(overrides, dict):
            overrides = {}

        workflow_id = row["workflow_id"]
        if workflow_id:
            # Workflow Bot: may have mode='group' with multiple agents; never misclassify as bot group.
            entry = {
                "conversationId": cid,
                "botId": chat_link["bot_id"] if chat_link else cid,
                "name": (row["title"] or "").strip() or "Bot",
                "avatar": str(profile_data.get("avatar") or "penguin"),
                "purpose": str(profile_data.get("purpose") or ""),
                "sourceKind": "workflow",
                "agentId": None,
                "workflowId": workflow_id if workflow_id in existing_workflows else None,
                "missingWorkflowId": None if workflow_id in existing_workflows else workflow_id,
                "modelId": None,
                "reasoningEffort": None,
                "archived": bool(row["archived"]),
            }
            bots.append(entry)
            bot_by_conv[entry["botId"]] = entry
            continue

        if len(agent_ids) != 1 or not isinstance(agent_ids[0], str) or not agent_ids[0].strip():
            corrupted.append({
                "conversationId": cid,
                "title": row["title"],
                "reason": "非群聊且未绑定编排的 Bot 必须且仅能关联一位 Agent",
            })
            continue

        agent_id = agent_ids[0]
        agent_override = (overrides.get("agents") or {}).get(agent_id) if isinstance(overrides.get("agents"), dict) else None
        model_id = str(agent_override.get("modelId")).strip() if isinstance(agent_override, dict) and agent_override.get("modelId") else None
        effort = str(agent_override.get("reasoningEffort")).strip() if isinstance(agent_override, dict) and agent_override.get("reasoningEffort") else None
        entry = {
            "conversationId": cid,
            "botId": chat_link["bot_id"] if chat_link else cid,
            "name": (row["title"] or "").strip() or "Bot",
            "avatar": str(profile_data.get("avatar") or "penguin"),
            "purpose": str(profile_data.get("purpose") or ""),
            "sourceKind": "agent",
            "agentId": agent_id if agent_id in existing_agents else None,
            "missingAgentId": None if agent_id in existing_agents else agent_id,
            "workflowId": None,
            "modelId": model_id or None,
            "reasoningEffort": effort or None,
            "archived": bool(row["archived"]),
        }
        bots.append(entry)
        bot_by_conv[entry["botId"]] = entry

    # Also include existing bots rows (in case some were already created via new API)
    existing_bot_rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM bots").fetchall()}
    group_ids = {g["conversationId"] for g in groups}

    # Compute group snapshot diffs & name collisions
    group_diffs: list[dict[str, Any]] = []
    for g in groups:
        seen_names: dict[str, list[str]] = {}
        member_ids = [m["id"] for m in g["members"]]
        if g["defaultBotId"] and g["defaultBotId"] not in member_ids:
            group_diffs.append({
                "groupConversationId": g["conversationId"],
                "groupTitle": g["title"],
                "kind": "invalid_default_bot",
                "botId": g["defaultBotId"],
            })
        for pos, member in enumerate(g["members"]):
            mid = member["id"]
            source = bot_by_conv.get(mid)
            existing_bot = existing_bot_rows.get(mid)
            if source is None and existing_bot is None:
                group_diffs.append({
                    "groupConversationId": g["conversationId"],
                    "groupTitle": g["title"],
                    "kind": "missing_member",
                    "botId": mid,
                    "snapshotName": member.get("name"),
                    "position": pos,
                })
                continue
            live_name = (existing_bot["name"] if existing_bot else source["name"])  # type: ignore[index]
            live_model = (existing_bot["model_id"] if existing_bot else source["modelId"])  # type: ignore[index]
            norm_name = live_name.strip().casefold()
            seen_names.setdefault(norm_name, []).append(mid)
            diffs: dict[str, Any] = {}
            if member.get("name") and member["name"] != live_name:
                diffs["name"] = {"snapshot": member["name"], "live": live_name}
            if source and member.get("purpose", "") != source["purpose"]:
                diffs["purpose"] = {"snapshot": member.get("purpose", ""), "live": source["purpose"]}
            if (member.get("modelId") or None) != (live_model or None):
                diffs["modelId"] = {"snapshot": member.get("modelId"), "live": live_model}
            if diffs:
                group_diffs.append({
                    "groupConversationId": g["conversationId"],
                    "groupTitle": g["title"],
                    "kind": "snapshot_diff",
                    "botId": mid,
                    "differences": diffs,
                })
        for norm_name, ids in seen_names.items():
            if len(ids) > 1 or norm_name in ("everyone", "所有人"):
                group_diffs.append({
                    "groupConversationId": g["conversationId"],
                    "groupTitle": g["title"],
                    "kind": "name_conflict",
                    "name": norm_name,
                    "botIds": ids,
                })

    # Inspect workflow bot node references without mutating graphs
    workflow_refs: list[dict[str, Any]] = []
    for wf in conn.execute("SELECT id, name, revision, nodes_json FROM workflows").fetchall():
        ok, nodes = _parse_json_strict(wf["nodes_json"])
        if not ok or not isinstance(nodes, list):
            continue
        for node in nodes:
            if not isinstance(node, dict):
                continue
            data = node.get("data")
            if not isinstance(data, dict) or data.get("kind") != "bot":
                continue
            ref_id = data.get("botId")
            target_kind = data.get("targetKind")
            in_bots = ref_id in bot_by_conv or ref_id in existing_bot_rows
            in_groups = ref_id in group_ids
            if in_bots and in_groups:
                status = "ambiguous"
            elif in_bots:
                status = "bot"
            elif in_groups:
                status = "group"
            else:
                status = "missing"
            workflow_refs.append({
                "workflowId": wf["id"],
                "workflowName": wf["name"],
                "workflowRevision": wf["revision"],
                "nodeId": node.get("id"),
                "botId": ref_id,
                "targetKind": target_kind,
                "resolvedKind": status,
            })

    counts = {
        "conversations": conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0],
        "messages": conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
        "workspaces": conn.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0],
        "workflows": conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0],
        "ordinaryConversations": len(ordinary),
        "bots": len(bots),
        "groups": len(groups),
        "corrupted": len(corrupted),
        "workflowBotNodes": len(workflow_refs),
    }

    return {
        "counts": counts,
        "ordinary": ordinary,
        "bots": bots,
        "groups": groups,
        "corrupted": corrupted,
        "groupDiffs": group_diffs,
        "workflowRefs": workflow_refs,
    }


def backup_bot_migration_state(conn: sqlite3.Connection, backup_dir: Path) -> dict[str, Any]:
    """Create a consistent SQLite online backup alongside existing managed bots files."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    db_backup_path = backup_dir / "agenthub.db"
    dst = sqlite3.connect(str(db_backup_path))
    try:
        conn.backup(dst)
    finally:
        dst.close()

    bots_root = get_bots_root()
    bots_backup_dir = backup_dir / "bots"
    if bots_backup_dir.exists():
        shutil.rmtree(bots_backup_dir)
    if bots_root.exists():
        shutil.copytree(bots_root, bots_backup_dir)

    report = preflight_bot_migration(conn)
    manifest = {
        "createdAt": int(time.time() * 1000),
        "counts": report["counts"],
        "botsRootCopied": bots_root.exists(),
    }
    (backup_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def restore_bot_migration_backup(backup_dir: Path, target_db_path: Path, target_bots_root: Path) -> dict[str, Any]:
    """Restore SQLite database and managed bots directory as a matched pair."""
    src_db = backup_dir / "agenthub.db"
    if not src_db.is_file():
        raise FileNotFoundError(f"备份数据库不存在: {src_db}")
    target_db_path.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(str(src_db))
    dst_conn = sqlite3.connect(str(target_db_path))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    src_bots = backup_dir / "bots"
    if target_bots_root.exists():
        shutil.rmtree(target_bots_root)
    if src_bots.exists():
        shutil.copytree(src_bots, target_bots_root)
    manifest_path = backup_dir / "manifest.json"
    return json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}


_REPAIR_PRIMARY_MODEL_OVERRIDE_V1 = "primary_chat_model_override_v1"


def _strip_matching_primary_overrides(
    conn: sqlite3.Connection,
    conversation_id: str,
    agent_id: str,
    model_id: str | None,
    reasoning_effort: str | None,
) -> bool:
    if not agent_id or (not model_id and not reasoning_effort):
        return False
    ov_row = conn.execute("SELECT runtime_overrides_json FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
    ok, overrides = _parse_json_strict(ov_row["runtime_overrides_json"] if ov_row else "{}")
    if not ok or not isinstance(overrides, dict):
        return False
    agents_ov = overrides.get("agents")
    if not isinstance(agents_ov, dict) or not isinstance(agents_ov.get(agent_id), dict):
        return False
    agent_ov = dict(agents_ov[agent_id])
    changed = False
    if model_id and agent_ov.get("modelId") == model_id:
        agent_ov.pop("modelId", None)
        changed = True
    if reasoning_effort and agent_ov.get("reasoningEffort") == reasoning_effort:
        agent_ov.pop("reasoningEffort", None)
        changed = True
    if not changed:
        return False
    if agent_ov:
        agents_ov[agent_id] = agent_ov
    else:
        agents_ov.pop(agent_id, None)
    if not agents_ov:
        overrides.pop("agents", None)
    conn.execute(
        "UPDATE conversations SET runtime_overrides_json = ? WHERE id = ?",
        (json.dumps(overrides, ensure_ascii=False), conversation_id),
    )
    return True


def _repair_primary_chat_model_overrides_v1(conn: sqlite3.Connection) -> int:
    """One-time versioned repair: strip redundant Bot default model/effort copied to primary chats on earlier versions."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS bot_schema_repairs (key TEXT PRIMARY KEY, applied_at INTEGER NOT NULL)"
    )
    if conn.execute(
        "SELECT 1 FROM bot_schema_repairs WHERE key = ?", (_REPAIR_PRIMARY_MODEL_OVERRIDE_V1,)
    ).fetchone():
        return 0
    rows = conn.execute(
        """SELECT b.id AS bot_id, b.agent_id, b.model_id, b.reasoning_effort, bc.conversation_id
           FROM bots b
           JOIN bot_chats bc ON bc.bot_id = b.id AND bc.is_primary = 1
           WHERE b.source_kind = 'agent' AND b.agent_id IS NOT NULL
             AND (b.model_id IS NOT NULL OR b.reasoning_effort IS NOT NULL)"""
    ).fetchall()
    repaired = 0
    for row in rows:
        if _strip_matching_primary_overrides(
            conn, row["conversation_id"], row["agent_id"], row["model_id"], row["reasoning_effort"]
        ):
            repaired += 1
    conn.execute(
        "INSERT OR IGNORE INTO bot_schema_repairs(key, applied_at) VALUES(?, ?)",
        (_REPAIR_PRIMARY_MODEL_OVERRIDE_V1, int(time.time() * 1000)),
    )
    conn.commit()
    return repaired


def migrate_legacy_bots(
    conn: sqlite3.Connection,
    *,
    fail_after_seed_bot_id: str | None = None,
) -> dict[str, Any]:
    """Idempotently migrate legacy Bot conversations and group snapshots into standalone tables."""
    bot_files.recover_all_pending_file_ops(conn)
    report = preflight_bot_migration(conn)
    now = int(time.time() * 1000)

    created_bots = 0
    activated_pending = 0
    created_group_members = 0
    skipped_ready = 0

    for item in report["corrupted"]:
        cid = item["conversationId"]
        conn.execute(
            """INSERT INTO bot_migrations(legacy_conversation_id, kind, target_bot_id, status, diff_json, updated_at)
               VALUES(?, 'corrupted', NULL, 'corrupted', ?, ?)
               ON CONFLICT(legacy_conversation_id) DO UPDATE SET
               kind='corrupted', status='corrupted', diff_json=excluded.diff_json, updated_at=excluded.updated_at""",
            (cid, json.dumps(item, ensure_ascii=False), now),
        )
    conn.commit()

    # Phase 1: Migrate standalone Bots (single Agent & published Workflow Bots)
    for item in report["bots"]:
        cid = item["conversationId"]
        existing_mig = conn.execute(
            "SELECT target_bot_id, status FROM bot_migrations WHERE legacy_conversation_id = ?", (cid,)
        ).fetchone()
        bot_id = (existing_mig["target_bot_id"] if existing_mig and existing_mig["target_bot_id"] else item["botId"])

        existing_bot = conn.execute("SELECT id, state FROM bots WHERE id = ?", (bot_id,)).fetchone()
        existing_chat = conn.execute("SELECT bot_id FROM bot_chats WHERE conversation_id = ?", (cid,)).fetchone()
        if existing_bot and existing_bot["state"] in ("active", "archived") and existing_chat:
            # Ensure migration record is marked ready if absent, without touching user files
            if not existing_mig or existing_mig["status"] != "ready":
                conn.execute(
                    """INSERT INTO bot_migrations(legacy_conversation_id, kind, target_bot_id, status, diff_json, updated_at)
                       VALUES(?, 'bot', ?, 'ready', NULL, ?)
                       ON CONFLICT(legacy_conversation_id) DO UPDATE SET
                       target_bot_id=excluded.target_bot_id, status='ready', updated_at=excluded.updated_at""",
                    (cid, bot_id, now),
                )
                conn.commit()
            skipped_ready += 1
            continue

        # Record pending migration + pending bot row before seeding files
        conn.execute(
            """INSERT INTO bot_migrations(legacy_conversation_id, kind, target_bot_id, status, diff_json, updated_at)
               VALUES(?, 'bot', ?, 'pending', NULL, ?)
               ON CONFLICT(legacy_conversation_id) DO UPDATE SET
               kind='bot', target_bot_id=excluded.target_bot_id, status='pending', updated_at=excluded.updated_at""",
            (cid, bot_id, now),
        )
        if not existing_bot:
            conn.execute(
                """INSERT INTO bots(
                    id, name, avatar, source_kind, agent_id, workflow_id,
                    model_id, reasoning_effort, memory_enabled, revision,
                    soul_hash, memory_hash, state, created_at, updated_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, 1, 1, '', '', 'pending', ?, ?)""",
                (
                    bot_id,
                    item["name"][:100],
                    item["avatar"],
                    item["sourceKind"],
                    item["agentId"],
                    item["workflowId"],
                    item["modelId"],
                    item["reasoningEffort"],
                    now,
                    now,
                ),
            )
            created_bots += 1
        conn.commit()

        # Seed missing SOUL.md / MEMORY.md (never overwrites existing files!)
        soul_hash, memory_hash = bot_files.seed_bot_files(bot_id, soul_content=item["purpose"], memory_content="")

        if fail_after_seed_bot_id and bot_id == fail_after_seed_bot_id:
            raise RuntimeError(f"Simulated crash after seeding files for {bot_id}")

        target_state = "archived" if item["archived"] else "active"
        conn.execute(
            """INSERT OR IGNORE INTO bot_chats(conversation_id, bot_id, is_primary, created_at)
               VALUES(?, ?, 1, ?)""",
            (cid, bot_id, now),
        )
        conn.execute(
            """UPDATE bots SET soul_hash = ?, memory_hash = ?, state = ?, updated_at = ?
               WHERE id = ? AND state = 'pending'""",
            (soul_hash, memory_hash, target_state, now, bot_id),
        )
        # Strip migrated model/effort defaults from the primary chat's local overrides so
        # subsequent Bot default model edits propagate to the primary chat.
        if item["sourceKind"] == "agent" and item["agentId"] and (item["modelId"] or item["reasoningEffort"]):
            _strip_matching_primary_overrides(conn, cid, item["agentId"], item["modelId"], item["reasoningEffort"])
        conn.execute(
            """UPDATE bot_migrations SET status = 'ready', updated_at = ? WHERE legacy_conversation_id = ?""",
            (now, cid),
        )
        conn.commit()
        activated_pending += 1

    repaired_primary_overrides = _repair_primary_chat_model_overrides_v1(conn)

    # Phase 2: Migrate group member relationships in exact order
    known_bots = {r[0] for r in conn.execute("SELECT id FROM bots").fetchall()}
    for grp in report["groups"]:
        gid = grp["conversationId"]
        existing_mig = conn.execute(
            "SELECT status FROM bot_migrations WHERE legacy_conversation_id = ?", (gid,)
        ).fetchone()
        existing_members = conn.execute(
            "SELECT COUNT(*) FROM bot_group_members WHERE group_conversation_id = ?", (gid,)
        ).fetchone()[0]
        if existing_mig and existing_mig["status"] == "ready" and existing_members > 0:
            skipped_ready += 1
            continue

        for pos, member in enumerate(grp["members"]):
            mid = member["id"]
            fallback = None if mid in known_bots else json.dumps(member, ensure_ascii=False)
            cur = conn.execute(
                """INSERT OR IGNORE INTO bot_group_members(group_conversation_id, bot_id, position, fallback_snapshot_json)
                   VALUES(?, ?, ?, ?)""",
                (gid, mid, pos, fallback),
            )
            created_group_members += cur.rowcount

        grp_diffs = [d for d in report["groupDiffs"] if d["groupConversationId"] == gid]
        conn.execute(
            """INSERT INTO bot_migrations(legacy_conversation_id, kind, target_bot_id, status, diff_json, updated_at)
               VALUES(?, 'group', NULL, 'ready', ?, ?)
               ON CONFLICT(legacy_conversation_id) DO UPDATE SET
               kind='group', status='ready', diff_json=excluded.diff_json, updated_at=excluded.updated_at""",
            (gid, json.dumps(grp_diffs, ensure_ascii=False) if grp_diffs else None, now),
        )
        conn.commit()

    return {
        "createdBots": created_bots,
        "activatedPendingBots": activated_pending,
        "repairedPrimaryOverrides": repaired_primary_overrides,
        "createdGroupMembers": created_group_members,
        "skippedReady": skipped_ready,
        "corrupted": report["corrupted"],
        "groupDiffs": report["groupDiffs"],
        "workflowRefs": report["workflowRefs"],
        "counts": report["counts"],
    }
