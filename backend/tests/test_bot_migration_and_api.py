from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from app.config import get_bots_root
from app.db.bootstrap import bootstrap_database
from app.db.client import db_read, db_tx
from app.services import bot_files, bot_migration
from app.workflow import repository as repo
from tests.test_conversation_bots import save
from tests.test_workflows import client, edge, node


def _create_legacy_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    bootstrap_database(conn)
    now = int(time.time() * 1000)

    # 1. Ordinary chat
    conn.execute(
        "INSERT INTO conversations(id,title,mode,agent_ids,is_bot,created_at,updated_at) VALUES('conv_ord','Ordinary','single','[\"ag_frontend\"]',0,?,?)",
        (now, now),
    )
    conn.execute("INSERT INTO workspaces(id,conversation_id,root_path,mode,created_at) VALUES('ws_ord','conv_ord','/tmp/ord','sandbox',?)", (now,))
    conn.execute("INSERT INTO messages(id,conversation_id,role,parts,status,created_at) VALUES('m_ord','conv_ord','user','[{\"type\":\"text\",\"content\":\"hi\"}]','complete',?)", (now,))

    # 2. Single-agent legacy Bot (review) with model override
    conn.execute(
        """INSERT INTO conversations(id,title,mode,agent_ids,is_bot,bot_profile_json,runtime_overrides_json,created_at,updated_at)
           VALUES('conv_review','review','single','[\"ag_frontend\"]',1,?,?,?,?)""",
        (
            json.dumps({"avatar": "fox", "purpose": "只审查代码，不主动改文件"}, ensure_ascii=False),
            json.dumps({"agents": {"ag_frontend": {"modelId": "gpt-4o", "reasoningEffort": "high"}}}),
            now,
            now,
        ),
    )
    conn.execute("INSERT INTO workspaces(id,conversation_id,root_path,mode,created_at) VALUES('ws_rev','conv_review','/tmp/rev','sandbox',?)", (now,))
    conn.execute("INSERT INTO messages(id,conversation_id,role,parts,status,created_at) VALUES('m_rev1','conv_review','user','[{\"type\":\"text\",\"content\":\"review this\"}]','complete',?)", (now,))

    # 3. Workflow-backed legacy Bot with mode='group' (multiple agents) — MUST NOT be misclassified as bot group!
    wf_nodes = [
        {"id": "n1", "type": "workflowNode", "position": {"x": 0, "y": 0}, "data": {"kind": "agent", "title": "A", "agentId": "ag_frontend"}},
        {"id": "n2", "type": "workflowNode", "position": {"x": 100, "y": 0}, "data": {"kind": "agent", "title": "B", "agentId": "ag_orchestrator"}},
    ]
    conn.execute(
        "INSERT INTO workflows(id,name,description,version,revision,nodes_json,edges_json,created_at,updated_at) VALUES('wf_pub','Bot · pipeline','',1,3,?,'[]',?,?)",
        (json.dumps(wf_nodes), now, now),
    )
    conn.execute(
        """INSERT INTO conversations(id,title,mode,agent_ids,workflow_id,is_bot,bot_profile_json,created_at,updated_at)
           VALUES('conv_wfbot','pipeline','group','[\"ag_orchestrator\",\"ag_frontend\"]','wf_pub',1,?,?,?)""",
        (json.dumps({"avatar": "owl", "purpose": "多阶段发布检查"}, ensure_ascii=False), now, now),
    )
    conn.execute("INSERT INTO workspaces(id,conversation_id,root_path,mode,created_at) VALUES('ws_wf','conv_wfbot','/tmp/wf','sandbox',?)", (now,))

    # 4. Legacy Bot Group referencing conv_review (with stale snapshot), conv_wfbot, and a missing member
    group_payload = {
        "members": [
            {"id": "conv_review", "name": "old-review", "agentId": "ag_frontend", "purpose": "stale purpose", "modelId": "old-model"},
            {"id": "conv_wfbot", "name": "pipeline", "agentId": "ag_orchestrator", "workflowId": "wf_pub"},
            {"id": "conv_gone", "name": "deleted-bot", "agentId": "ag_frontend", "purpose": "gone"},
        ],
        "defaultBotId": "conv_review",
    }
    conn.execute(
        """INSERT INTO conversations(id,title,mode,agent_ids,is_bot,bot_group_json,created_at,updated_at)
           VALUES('conv_grp','发布检查','group','[\"ag_frontend\",\"ag_orchestrator\"]',1,?,?,?)""",
        (json.dumps(group_payload, ensure_ascii=False), now, now),
    )
    conn.execute("INSERT INTO workspaces(id,conversation_id,root_path,mode,created_at) VALUES('ws_grp','conv_grp','/tmp/grp','sandbox',?)", (now,))

    # 5. Corrupted legacy Bot record (invalid JSON)
    conn.execute(
        """INSERT INTO conversations(id,title,mode,agent_ids,is_bot,bot_group_json,created_at,updated_at)
           VALUES('conv_bad','broken','group','[]',1,'{not-json',?,?)""",
        (now, now),
    )

    # 6. Legacy workflow referencing conv_review and conv_grp without targetKind
    canvas_nodes = [
        {"id": "b1", "type": "workflowNode", "position": {"x": 0, "y": 0}, "data": {"kind": "bot", "title": "Review", "botId": "conv_review"}},
        {"id": "b2", "type": "workflowNode", "position": {"x": 200, "y": 0}, "data": {"kind": "bot", "title": "Group", "botId": "conv_grp"}},
    ]
    conn.execute(
        "INSERT INTO workflows(id,name,description,version,revision,nodes_json,edges_json,created_at,updated_at) VALUES('wf_canvas','Canvas','',1,5,?,'[]',?,?)",
        (json.dumps(canvas_nodes), now, now),
    )
    conn.commit()
    return conn


def test_preflight_idempotent_migration_and_interrupted_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path / "data"))
    db_path = tmp_path / "data" / "agenthub.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = _create_legacy_db(db_path)

    # Read-only preflight classification & diff report
    pre = bot_migration.preflight_bot_migration(conn)
    assert pre["ordinary"] == ["conv_ord"]
    assert {b["botId"] for b in pre["bots"]} == {"conv_review", "conv_wfbot"}
    assert [g["conversationId"] for g in pre["groups"]] == ["conv_grp"]
    assert [c["conversationId"] for c in pre["corrupted"]] == ["conv_bad"]
    wf_bot_entry = next(b for b in pre["bots"] if b["botId"] == "conv_wfbot")
    assert wf_bot_entry["sourceKind"] == "workflow" and wf_bot_entry["workflowId"] == "wf_pub"
    assert any(d["kind"] == "snapshot_diff" and d["botId"] == "conv_review" for d in pre["groupDiffs"])
    assert any(d["kind"] == "missing_member" and d["botId"] == "conv_gone" for d in pre["groupDiffs"])
    assert {r["botId"]: r["resolvedKind"] for r in pre["workflowRefs"]} == {"conv_review": "bot", "conv_grp": "group"}

    # Backup before migration
    backup_dir = tmp_path / "backup"
    manifest = bot_migration.backup_bot_migration_state(conn, backup_dir)
    assert manifest["counts"]["messages"] == 2

    # Simulate interruption after seeding files for conv_review (before activation)
    try:
        bot_migration.migrate_legacy_bots(conn, fail_after_seed_bot_id="conv_review")
        assert False, "expected simulated crash"
    except RuntimeError:
        pass
    assert conn.execute("SELECT state FROM bots WHERE id='conv_review'").fetchone()[0] == "pending"
    assert (get_bots_root() / "conv_review" / "SOUL.md").is_file()

    # Re-run migration: recovers pending bot cleanly without overwriting SOUL.md
    (get_bots_root() / "conv_review" / "SOUL.md").write_text("用户刚改过的职责", encoding="utf-8")
    first = bot_migration.migrate_legacy_bots(conn)
    assert first["activatedPendingBots"] >= 2
    assert bot_files.read_managed_file("conv_review", "soul")[0] == "用户刚改过的职责"
    assert conn.execute("SELECT state, model_id, reasoning_effort FROM bots WHERE id='conv_review'").fetchone()[:] == ("active", "gpt-4o", "high")
    # Migrated model/effort defaults must be removed from primary chat's local overrides so Bot edits take effect
    migrated_overrides = json.loads(
        conn.execute("SELECT runtime_overrides_json FROM conversations WHERE id='conv_review'").fetchone()[0] or "{}"
    )
    assert "ag_frontend" not in (migrated_overrides.get("agents") or {})
    assert conn.execute("SELECT source_kind, workflow_id, agent_id FROM bots WHERE id='conv_wfbot'").fetchone()[:] == ("workflow", "wf_pub", None)

    # Group members preserved in exact order with missing member fallback snapshot
    gm_rows = conn.execute(
        "SELECT bot_id, position, fallback_snapshot_json FROM bot_group_members WHERE group_conversation_id='conv_grp' ORDER BY position"
    ).fetchall()
    assert [(r["bot_id"], r["position"]) for r in gm_rows] == [("conv_review", 0), ("conv_wfbot", 1), ("conv_gone", 2)]
    assert gm_rows[2]["fallback_snapshot_json"] is not None

    # Canvas workflow revision untouched
    assert conn.execute("SELECT revision FROM workflows WHERE id='wf_canvas'").fetchone()[0] == 5

    # Second migration adds zero new rows and preserves custom files, messages, workspaces, published copies
    second = bot_migration.migrate_legacy_bots(conn)
    assert second["createdBots"] == 0 and second["activatedPendingBots"] == 0 and second["createdGroupMembers"] == 0
    assert bot_files.read_managed_file("conv_review", "soul")[0] == "用户刚改过的职责"
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0] == 4
    conn.close()

    # Restore backup pair and verify pre-migration state restored cleanly
    restored_db = tmp_path / "restored" / "agenthub.db"
    restored_bots = tmp_path / "restored" / "bots"
    bot_migration.restore_bot_migration_backup(backup_dir, restored_db, restored_bots)
    rconn = sqlite3.connect(str(restored_db))
    assert rconn.execute("SELECT COUNT(*) FROM bots").fetchone()[0] == 0
    assert rconn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2
    rconn.close()


def test_r2_p2_1_already_migrated_bot_model_override_repair_preserves_user_override(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path / "data"))
    db_path = tmp_path / "data" / "agenthub.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    bootstrap_database(conn)
    now = int(time.time() * 1000)

    # Simulate two Bots that were ALREADY migrated on an earlier version (bot_migrations.status='ready')
    for cid, bid, ov_model in (
        ("conv_auto", "bot_auto", "model-a"),       # auto-duplicated default -> should be repaired
        ("conv_custom", "bot_custom", "model-user"),  # user-chosen local override -> must be preserved
    ):
        conn.execute(
            """INSERT INTO conversations(id,title,mode,agent_ids,is_bot,bot_profile_json,runtime_overrides_json,created_at,updated_at)
               VALUES(?, ?, 'single', '["ag_frontend"]', 1, '{"avatar":"fox","purpose":"review"}', ?, ?, ?)""",
            (cid, bid, json.dumps({"agents": {"ag_frontend": {"modelId": ov_model, "reasoningEffort": "high"}}}), now, now),
        )
        conn.execute(
            "INSERT INTO workspaces(id,conversation_id,root_path,mode,created_at) VALUES(?, ?, ?, 'sandbox', ?)",
            (f"ws_{cid}", cid, str(tmp_path / cid), now),
        )
        conn.execute(
            """INSERT INTO bots(id,name,avatar,source_kind,agent_id,model_id,reasoning_effort,memory_enabled,revision,soul_hash,memory_hash,state,created_at,updated_at)
               VALUES(?, ?, 'fox', 'agent', 'ag_frontend', 'model-a', 'high', 1, 1, 'h1', 'h2', 'active', ?, ?)""",
            (bid, bid, now, now),
        )
        conn.execute("INSERT INTO bot_chats(conversation_id, bot_id, is_primary, created_at) VALUES(?, ?, 1, ?)", (cid, bid, now))
        conn.execute(
            "INSERT INTO bot_migrations(legacy_conversation_id, kind, target_bot_id, status, updated_at) VALUES(?, 'bot', ?, 'ready', ?)",
            (cid, bid, now),
        )
    conn.commit()

    res1 = bot_migration.migrate_legacy_bots(conn)
    assert res1["repairedPrimaryOverrides"] == 2  # both had reasoningEffort='high'; conv_auto also had modelId='model-a'

    auto_ov = json.loads(conn.execute("SELECT runtime_overrides_json FROM conversations WHERE id='conv_auto'").fetchone()[0])
    custom_ov = json.loads(conn.execute("SELECT runtime_overrides_json FROM conversations WHERE id='conv_custom'").fetchone()[0])
    assert "agents" not in auto_ov
    assert custom_ov["agents"]["ag_frontend"]["modelId"] == "model-user"

    # Second run is a strict no-op (versioned one-time repair)
    res2 = bot_migration.migrate_legacy_bots(conn)
    assert res2["repairedPrimaryOverrides"] == 0
    conn.close()


def test_bot_crud_multi_chat_rename_conflicts_and_legacy_compat(client, tmp_path):
    # Create via new POST /api/bots
    res = client.post("/api/bots", json={
        "name": "review",
        "avatar": "fox",
        "purpose": "先列出阻塞发布的问题。",
        "agentId": "ag_frontend",
        "modelId": "gpt-4o",
        "reasoningEffort": "high",
    })
    assert res.status_code == 201, res.text
    payload = res.json()
    bot_id = payload["botId"]
    primary_id = payload["primaryConversationId"]
    assert bot_id.startswith("bot_") and primary_id.startswith("conv_")
    assert payload["bot"]["revision"] == 1
    assert payload["conversation"]["botId"] == bot_id
    assert payload["conversation"]["isPrimaryBotChat"] is True

    # Create additional chat under review: defaults to new sandbox + ask approval
    chat_res = client.post(f"/api/bots/{bot_id}/chats", json={"title": "支付模块审查"})
    assert chat_res.status_code == 201, chat_res.text
    extra_chat = chat_res.json()["conversation"]
    assert extra_chat["botId"] == bot_id
    assert extra_chat["isPrimaryBotChat"] is False
    assert extra_chat["workspaceMode"] == "sandbox"
    assert extra_chat["approvalMode"] == "ask"
    assert extra_chat["title"] == "支付模块审查"

    # Renaming a chat does NOT rename the Bot
    renamed_chat = client.patch(f"/api/conversations/{primary_id}", json={"title": "主聊天自定义名"})
    assert renamed_chat.status_code == 200
    assert client.get(f"/api/bots/{bot_id}").json()["bot"]["name"] == "review"

    # Primary chat cannot be deleted directly, additional chat can be deleted
    assert client.delete(f"/api/conversations/{primary_id}").status_code == 400
    assert client.delete(f"/api/conversations/{extra_chat['id']}").status_code == 200

    # Create second Bot and a group containing both -> test rename conflict & reserved names
    res2 = client.post("/api/bots", json={"name": "writer", "agentId": "ag_frontend"})
    assert res2.status_code == 201
    bot2_id = res2.json()["botId"]
    grp = client.post("/api/conversations/bot-groups", json={
        "title": "发布检查",
        "botIds": [bot_id, bot2_id],
        "defaultBotId": bot_id,
    })
    assert grp.status_code == 201, grp.text

    # Bot detail includes impacted groups
    detail = client.get(f"/api/bots/{bot_id}").json()["bot"]
    assert any(g["name"] == "发布检查" for g in detail["impacts"]["groups"])

    # Rename conflict (case-insensitive + trimmed) and reserved names rejected
    assert client.patch(f"/api/bots/{bot_id}", json={"expectedRevision": detail["revision"], "name": "  WRITER "}).status_code == 400
    assert client.patch(f"/api/bots/{bot_id}", json={"expectedRevision": detail["revision"], "name": "everyone"}).status_code == 400
    assert client.patch(f"/api/bots/{bot_id}", json={"expectedRevision": detail["revision"], "name": "所有人"}).status_code == 400

    # Valid rename succeeds and bumps revision
    ok_rename = client.patch(f"/api/bots/{bot_id}", json={"expectedRevision": detail["revision"], "name": "审查员"})
    assert ok_rename.status_code == 200
    assert ok_rename.json()["bot"]["name"] == "审查员"
    assert ok_rename.json()["bot"]["revision"] == detail["revision"] + 1

    # Stale revision returns 409
    assert client.patch(f"/api/bots/{bot_id}", json={"expectedRevision": detail["revision"], "name": "其他"}).status_code == 409

    # Archive & restore Bot
    rev = ok_rename.json()["bot"]["revision"]
    arch = client.patch(f"/api/bots/{bot_id}", json={"expectedRevision": rev, "state": "archived"})
    assert arch.status_code == 200 and arch.json()["bot"]["state"] == "archived"
    # Cannot open new chat while archived
    assert client.post(f"/api/bots/{bot_id}/chats", json={}).status_code == 400
    # Restore
    rest = client.patch(f"/api/bots/{bot_id}", json={"expectedRevision": arch.json()["bot"]["revision"], "state": "active"})
    assert rest.status_code == 200 and rest.json()["bot"]["state"] == "active"
