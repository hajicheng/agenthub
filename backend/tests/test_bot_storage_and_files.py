from __future__ import annotations

import os
import sqlite3
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from app.config import get_bots_root
from app.db.bootstrap import bootstrap_database
from app.services import bot_files
from app.services.workspace_utils import is_path_safe, resolve_safe_path


def _setup_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    bootstrap_database(conn)
    return conn


def _insert_bot(conn: sqlite3.Connection, bot_id: str = "bot_review", *, agent_id: str | None = "ag_frontend", workflow_id: str | None = None, state: str = "active") -> None:
    source_kind = "workflow" if workflow_id else "agent"
    conn.execute(
        """INSERT INTO bots(id, name, avatar, source_kind, agent_id, workflow_id, revision, soul_hash, memory_hash, state, created_at, updated_at)
           VALUES(?, 'review', 'penguin', ?, ?, ?, 1, '', '', ?, 1, 1)""",
        (bot_id, source_kind, agent_id, workflow_id, state),
    )
    conn.commit()


def test_bootstrap_idempotent_new_and_legacy_db_and_constraints():
    # Fresh DB bootstrapped twice
    db = _setup_db()
    bootstrap_database(db)

    # Verify execution source mutual exclusion CHECK constraint
    db.execute(
        "INSERT INTO workflows(id, name, created_at, updated_at) VALUES('wf_1', 'WF', 1, 1)"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            """INSERT INTO bots(id, name, avatar, source_kind, agent_id, workflow_id, created_at, updated_at)
               VALUES('bot_both', 'Bad', 'penguin', 'agent', 'ag_frontend', 'wf_1', 1, 1)"""
        )

    # Verify unique primary chat partial index
    _insert_bot(db, "bot_1")
    db.execute(
        "INSERT INTO conversations(id, title, mode, agent_ids, created_at, updated_at) VALUES('c1', 'C1', 'single', '[\"ag_frontend\"]', 1, 1)"
    )
    db.execute(
        "INSERT INTO conversations(id, title, mode, agent_ids, created_at, updated_at) VALUES('c2', 'C2', 'single', '[\"ag_frontend\"]', 1, 1)"
    )
    db.execute(
        "INSERT INTO conversations(id, title, mode, agent_ids, created_at, updated_at) VALUES('c3', 'C3', 'single', '[\"ag_frontend\"]', 1, 1)"
    )
    db.execute("INSERT INTO bot_chats(conversation_id, bot_id, is_primary, created_at) VALUES('c1', 'bot_1', 1, 1)")
    db.execute("INSERT INTO bot_chats(conversation_id, bot_id, is_primary, created_at) VALUES('c2', 'bot_1', 0, 2)")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO bot_chats(conversation_id, bot_id, is_primary, created_at) VALUES('c3', 'bot_1', 1, 3)")

    # Legacy DB missing new bot tables bootstrapped twice
    legacy = sqlite3.connect(":memory:")
    legacy.row_factory = sqlite3.Row
    bootstrap_database(legacy)
    for table in ("bot_migrations", "bot_run_contexts", "bot_memory_grants", "bot_group_members", "bot_chats", "bots"):
        legacy.execute(f"DROP TABLE {table}")
    bootstrap_database(legacy)
    bootstrap_database(legacy)
    tables = {r[0] for r in legacy.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"bots", "bot_chats", "bot_group_members", "bot_memory_grants", "bot_run_contexts", "bot_migrations"} <= tables
    db.close()
    legacy.close()


def test_managed_file_security_and_validation_preserve_original(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path / "data"))
    db = _setup_db()
    _insert_bot(db, "bot_sec")
    soul_hash, mem_hash = bot_files.seed_bot_files("bot_sec", "原始职责", "- 原始记忆\n")
    db.execute("UPDATE bots SET soul_hash=?, memory_hash=? WHERE id='bot_sec'", (soul_hash, mem_hash))
    db.commit()

    # Path traversal and invalid IDs rejected
    for bad_id in ("../escape", "a/b", "a\\b", "CON", "", "a..b", "bad space"):
        with pytest.raises(bot_files.BotFileSecurityError):
            bot_files.read_managed_file(bad_id, "soul")

    # Unsupported file kind rejected
    with pytest.raises(bot_files.BotFileSecurityError):
        bot_files.resolve_managed_file_path("bot_sec", "other")  # type: ignore[arg-type]

    # Oversized SOUL (>4000 chars) and MEMORY (>32 KiB) fail without altering disk
    with pytest.raises(bot_files.BotFileFormatError):
        bot_files.commit_managed_file(db, "bot_sec", "soul", "x" * 4001, 1)
    assert bot_files.read_managed_file("bot_sec", "soul")[0] == "原始职责"

    with pytest.raises(bot_files.BotFileFormatError):
        bot_files.commit_managed_file(db, "bot_sec", "memory", "a" * (32 * 1024 + 1), 1)
    assert bot_files.read_managed_file("bot_sec", "memory")[0] == "- 原始记忆\n"

    # NUL byte rejected
    with pytest.raises(bot_files.BotFileFormatError):
        bot_files.commit_managed_file(db, "bot_sec", "soul", "hello\x00world", 1)

    # Suspected credentials intercepted in memory
    with pytest.raises(bot_files.BotFileFormatError):
        bot_files.commit_managed_file(db, "bot_sec", "memory", "- key sk-proj-1234567890abcdefghij1234", 1, check_secrets=True)
    assert bot_files.read_managed_file("bot_sec", "memory")[0] == "- 原始记忆\n"

    # Invalid UTF-8 on disk rejected on read
    bad_utf8 = get_bots_root() / "bot_badutf8" / "SOUL.md"
    bad_utf8.parent.mkdir(parents=True, exist_ok=True)
    bad_utf8.write_bytes(b"\xff\xfe\xfa")
    with pytest.raises(bot_files.BotFileFormatError):
        bot_files.read_managed_file("bot_badutf8", "soul")

    # Directory in place of SOUL.md rejected
    dir_target = get_bots_root() / "bot_dirfile" / "SOUL.md"
    dir_target.mkdir(parents=True, exist_ok=True)
    with pytest.raises(bot_files.BotFileSecurityError):
        bot_files.read_managed_file("bot_dirfile", "soul")

    # Reparse point / symlink detection (unit-tested via lstat monkeypatch so it runs reliably without admin privileges on Windows)
    orig_lstat = os.lstat

    def fake_symlink_lstat(path):
        st = orig_lstat(path)
        if str(path).endswith("SOUL.md"):
            fake = list(st)
            fake[stat.ST_MODE] = stat.S_IFLNK | 0o777
            return os.stat_result(fake)
        return st

    monkeypatch.setattr(os, "lstat", fake_symlink_lstat)
    with pytest.raises(bot_files.BotFileSecurityError):
        bot_files.read_managed_file("bot_sec", "soul")
    monkeypatch.setattr(os, "lstat", orig_lstat)

    # Workspace security blocks managed bots root both for binding and tool paths
    bots_root = get_bots_root()
    assert not is_path_safe(str(bots_root))
    assert not is_path_safe(str(bots_root / "bot_sec"))
    parent_ws = {"mode": "local", "boundPath": str(tmp_path), "rootPath": str(tmp_path)}
    assert resolve_safe_path(parent_ws, "data/bots/bot_sec/SOUL.md") is None
    assert resolve_safe_path(parent_ws, "data/bots") is None
    db.close()


def test_optimistic_concurrency_external_edit_and_crash_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path / "data"))
    db_path = tmp_path / "test.db"
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    bootstrap_database(conn)
    _insert_bot(conn, "bot_conc")
    soul_hash, mem_hash = bot_files.seed_bot_files("bot_conc", "v1", "")
    conn.execute("UPDATE bots SET soul_hash=?, memory_hash=? WHERE id='bot_conc'", (soul_hash, mem_hash))
    conn.commit()

    # Two concurrent writers targeting revision 1: one succeeds, one gets 409 conflict
    barrier = Barrier(2)
    results = []

    def writer(label: str):
        local = sqlite3.connect(str(db_path), check_same_thread=False)
        local.row_factory = sqlite3.Row
        try:
            barrier.wait()
            res = bot_files.commit_managed_file(local, "bot_conc", "soul", f"content-{label}", 1)
            return ("ok", res["revision"], res["content"])
        except bot_files.BotRevisionConflictError as exc:
            return ("conflict", exc.current_revision, exc.current_content)
        finally:
            local.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(writer, ["A", "B"]))
    outcomes = sorted(r[0] for r in results)
    assert outcomes == ["conflict", "ok"]
    ok_res = next(r for r in results if r[0] == "ok")
    conflict_res = next(r for r in results if r[0] == "conflict")
    assert ok_res[1] == 2
    assert conflict_res[1] == 2
    assert conflict_res[2] == ok_res[2]

    # External legitimate edit bumps revision so stale expectedRevision gets 409
    soul_path = get_bots_root() / "bot_conc" / "SOUL.md"
    soul_path.write_text("external-edit", encoding="utf-8")
    with pytest.raises(bot_files.BotRevisionConflictError) as exc_info:
        bot_files.commit_managed_file(conn, "bot_conc", "soul", "stale-write", 2)
    assert exc_info.value.current_revision == 3
    assert exc_info.value.current_content == "external-edit"

    # Crash BEFORE os.replace -> recovery rolls back cleanly, original file intact
    class SimulatedCrash(RuntimeError):
        pass

    def crash_before():
        raise SimulatedCrash("power loss before replace")

    with pytest.raises(SimulatedCrash):
        bot_files.commit_managed_file(conn, "bot_conc", "soul", "v4-aborted", 3, before_replace_hook=crash_before)
    rec1 = bot_files.recover_pending_file_op(conn, "bot_conc")
    assert rec1 is not None and rec1["outcome"] == "rolled_back" and rec1["revision"] == 3
    assert bot_files.read_managed_file("bot_conc", "soul")[0] == "external-edit"

    # Crash AFTER os.replace -> recovery commits DB to targetRevision cleanly
    def crash_after():
        raise SimulatedCrash("power loss after replace")

    with pytest.raises(SimulatedCrash):
        bot_files.commit_managed_file(conn, "bot_conc", "soul", "v4-committed", 3, after_replace_hook=crash_after)
    rec2 = bot_files.recover_pending_file_op(conn, "bot_conc")
    assert rec2 is not None and rec2["outcome"] == "committed" and rec2["revision"] == 4
    assert bot_files.read_managed_file("bot_conc", "soul")[0] == "v4-committed"

    # Crash AFTER replace followed by unknown third-party content -> conflict reported, file preserved
    with pytest.raises(SimulatedCrash):
        bot_files.commit_managed_file(conn, "bot_conc", "soul", "v5-pending", 4, after_replace_hook=crash_after)
    soul_path.write_text("third-party-content", encoding="utf-8")
    with pytest.raises(bot_files.BotFileRecoveryConflictError):
        bot_files.recover_pending_file_op(conn, "bot_conc")
    assert soul_path.read_text(encoding="utf-8") == "third-party-content"
    conn.close()
