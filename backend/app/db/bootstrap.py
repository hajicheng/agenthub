from __future__ import annotations

import json
import sqlite3

from app.db.builtin_agents import get_builtin_agents
from app.tools.types import OUTPUT_TOOL_NAMES, TASK_TOOL_NAMES, WORKSPACE_TOOL_NAMES

PROVIDER_SESSIONS_DDL = """CREATE TABLE IF NOT EXISTS provider_sessions (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
        provider_instance_id TEXT NOT NULL REFERENCES provider_instances(id) ON DELETE CASCADE,
        driver_kind TEXT NOT NULL,
        continuation_key TEXT NOT NULL,
        native_thread_id TEXT NOT NULL,
        last_native_turn_id TEXT,
        model_id TEXT,
        runtime_options_json TEXT NOT NULL DEFAULT '{}',
        workspace_cwd TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        session_scope_key TEXT NOT NULL DEFAULT 'conversation',
        UNIQUE(conversation_id, agent_id, provider_instance_id, session_scope_key)
    )"""

DDL: list[str] = [
    """CREATE TABLE IF NOT EXISTS agents (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        avatar TEXT NOT NULL,
        description TEXT NOT NULL,
        capabilities TEXT NOT NULL,
        system_prompt TEXT NOT NULL,
        adapter_name TEXT NOT NULL,
        model_provider TEXT,
        model_id TEXT,
        api_key TEXT,
        api_base_url TEXT,
        tool_names TEXT NOT NULL,
        is_builtin INTEGER NOT NULL DEFAULT 0,
        is_orchestrator INTEGER NOT NULL DEFAULT 0,
        supports_vision INTEGER NOT NULL DEFAULT 1,
        created_at INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS conversations (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        mode TEXT NOT NULL,
        agent_ids TEXT NOT NULL,
        pinned_message_ids TEXT NOT NULL DEFAULT '[]',
        bookmarked_message_ids TEXT NOT NULL DEFAULT '[]',
        archived INTEGER NOT NULL DEFAULT 0,
        pinned_at INTEGER,
        fs_write_approval_mode TEXT NOT NULL DEFAULT 'review',
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_conv_updated ON conversations(updated_at)",
    """CREATE TABLE IF NOT EXISTS messages (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        role TEXT NOT NULL,
        agent_id TEXT REFERENCES agents(id),
        parts TEXT NOT NULL,
        status TEXT NOT NULL,
        parent_message_id TEXT,
        mentioned_agent_ids TEXT NOT NULL DEFAULT '[]',
        run_id TEXT,
        usage TEXT,
        created_at INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_messages_conv_created ON messages(conversation_id, created_at)",
    """CREATE TABLE IF NOT EXISTS artifacts (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        type TEXT NOT NULL,
        title TEXT NOT NULL,
        content TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1,
        parent_artifact_id TEXT,
        created_by_agent_id TEXT NOT NULL REFERENCES agents(id),
        created_at INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_artifacts_conv ON artifacts(conversation_id)",
    """CREATE TABLE IF NOT EXISTS workspaces (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL UNIQUE REFERENCES conversations(id) ON DELETE CASCADE,
        root_path TEXT NOT NULL,
        mode TEXT NOT NULL DEFAULT 'sandbox',
        bound_path TEXT,
        created_at INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS attachments (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        file_name TEXT NOT NULL,
        file_path TEXT NOT NULL,
        size INTEGER NOT NULL,
        mime_type TEXT NOT NULL,
        created_at INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_attachments_conv ON attachments(conversation_id)",
    """CREATE TABLE IF NOT EXISTS agent_runs (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        agent_id TEXT NOT NULL REFERENCES agents(id),
        trigger_message_id TEXT,
        status TEXT NOT NULL,
        error TEXT,
        parent_run_id TEXT,
        usage TEXT,
        started_at INTEGER NOT NULL,
        finished_at INTEGER
    )""",
    "CREATE INDEX IF NOT EXISTS idx_runs_parent ON agent_runs(parent_run_id)",
    "CREATE INDEX IF NOT EXISTS idx_runs_conversation_started ON agent_runs(conversation_id, started_at)",
    "CREATE INDEX IF NOT EXISTS idx_messages_run_created ON messages(run_id, created_at)",
    """CREATE TABLE IF NOT EXISTS delegated_tasks (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        parent_run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
        child_run_id TEXT NOT NULL UNIQUE REFERENCES agent_runs(id) ON DELETE CASCADE,
        target_agent_id TEXT NOT NULL REFERENCES agents(id),
        task_prompt TEXT NOT NULL,
        mode TEXT NOT NULL DEFAULT 'async',
        status TEXT NOT NULL DEFAULT 'running',
        delivery_status TEXT NOT NULL DEFAULT 'pending',
        result_summary TEXT,
        wake_item_id TEXT,
        created_at INTEGER NOT NULL,
        finished_at INTEGER
    )""",
    "CREATE INDEX IF NOT EXISTS idx_delegated_tasks_parent ON delegated_tasks(parent_run_id, delivery_status)",
    """CREATE TABLE IF NOT EXISTS conversation_context_summaries (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        summary TEXT NOT NULL,
        covered_until_message_id TEXT NOT NULL,
        covered_until_created_at INTEGER NOT NULL,
        source_message_count INTEGER NOT NULL,
        token_estimate INTEGER NOT NULL,
        model_provider TEXT,
        model_id TEXT,
        created_at INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_context_summaries_conv_created ON conversation_context_summaries(conversation_id, created_at)",
    """CREATE TABLE IF NOT EXISTS app_settings (
        id TEXT PRIMARY KEY,
        anthropic_api_key TEXT,
        anthropic_base_url TEXT,
        openai_api_key TEXT,
        deepseek_api_key TEXT,
        ark_api_key TEXT,
        companion_mode TEXT NOT NULL DEFAULT 'off',
        mobile_device_token TEXT,
        deployment_publish_enabled INTEGER NOT NULL DEFAULT 0,
        deployment_publish_dir TEXT,
        deployment_public_base_url TEXT,
        updated_at INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS run_steps (
        run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
        step_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        status TEXT NOT NULL,
        replay_policy TEXT NOT NULL,
        tool_call_id TEXT,
        result_json TEXT,
        restart_count INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (run_id, step_id)
    )""",
    """CREATE TABLE IF NOT EXISTS run_signals (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
        step_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        signal_key TEXT NOT NULL,
        status TEXT NOT NULL,
        payload_json TEXT,
        expires_at INTEGER,
        created_at INTEGER NOT NULL,
        delivered_at INTEGER,
        UNIQUE (run_id, signal_key)
    )""",
    """CREATE TABLE IF NOT EXISTS run_message_queue (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
        mode TEXT NOT NULL,
        content TEXT NOT NULL,
        attachments_json TEXT NOT NULL,
        request_id TEXT,
        status TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        position INTEGER NOT NULL DEFAULT 0,
        UNIQUE (conversation_id, request_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_run_queue_run ON run_message_queue(run_id, status, position)",
    """CREATE TABLE IF NOT EXISTS tool_approvals (
        id TEXT PRIMARY KEY REFERENCES run_signals(id) ON DELETE CASCADE,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        tool_name TEXT NOT NULL,
        request_json TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS tool_approval_grants (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        tool_name TEXT NOT NULL,
        scope_key TEXT NOT NULL,
        label TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        UNIQUE (conversation_id, tool_name, scope_key)
    )""",
    """CREATE TABLE IF NOT EXISTS provider_instances (
        id TEXT PRIMARY KEY,
        driver_kind TEXT NOT NULL,
        display_name TEXT NOT NULL,
        accent_color TEXT,
        enabled INTEGER NOT NULL DEFAULT 1,
        config_json TEXT NOT NULL DEFAULT '{}',
        env_json TEXT NOT NULL DEFAULT '{}',
        api_key TEXT,
        last_snapshot_json TEXT,
        last_probed_at INTEGER,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_provider_instances_kind ON provider_instances(driver_kind)",
    PROVIDER_SESSIONS_DDL,
    "CREATE INDEX IF NOT EXISTS idx_provider_sessions_conv ON provider_sessions(conversation_id)",
]

DDL.extend([
    """CREATE TABLE IF NOT EXISTS workflows (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  version INTEGER NOT NULL DEFAULT 1,
  revision INTEGER NOT NULL DEFAULT 0,
  nodes_json TEXT NOT NULL DEFAULT '[]',
  edges_json TEXT NOT NULL DEFAULT '[]',
  webhook_token TEXT,
  last_scheduled_at INTEGER,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS workflow_runs (
  id TEXT PRIMARY KEY,
  workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
  conversation_id TEXT REFERENCES conversations(id) ON DELETE SET NULL,
  idempotency_key TEXT UNIQUE,
  trigger_type TEXT NOT NULL DEFAULT 'manual',
  status TEXT NOT NULL,
  workspace_path TEXT NOT NULL,
  workspace_mode TEXT NOT NULL DEFAULT 'sandbox',
  graph_snapshot_json TEXT NOT NULL,
  input_json TEXT NOT NULL DEFAULT '{}',
  context_json TEXT NOT NULL DEFAULT '{}',
  parent_workflow_run_id TEXT REFERENCES workflow_runs(id) ON DELETE SET NULL,
  error TEXT,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  ended_at INTEGER
)""",
    """CREATE INDEX IF NOT EXISTS idx_workflow_runs_wf ON workflow_runs(workflow_id, created_at DESC)""",
    """CREATE INDEX IF NOT EXISTS idx_workflow_runs_conv ON workflow_runs(conversation_id, created_at DESC)""",
    """CREATE TABLE IF NOT EXISTS workflow_node_runs (
  id TEXT PRIMARY KEY,
  workflow_run_id TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
  node_id TEXT NOT NULL,
  node_kind TEXT NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 1,
  idempotency_key TEXT UNIQUE,
  status TEXT NOT NULL,
  agent_id TEXT REFERENCES agents(id) ON DELETE SET NULL,
  agent_run_id TEXT,
  provider_session_id TEXT,
  worktree_path TEXT,
  input_hash TEXT,
  input_snapshot_json TEXT NOT NULL DEFAULT '{}',
  output_json TEXT,
  error TEXT,
  started_at INTEGER,
  ended_at INTEGER,
  UNIQUE(workflow_run_id, node_id, attempt)
)""",
    """CREATE INDEX IF NOT EXISTS idx_wf_node_runs_run ON workflow_node_runs(workflow_run_id, node_id)""",
    """CREATE INDEX IF NOT EXISTS idx_wf_node_runs_agent_run ON workflow_node_runs(agent_run_id)""",
])

DDL.extend([
    """CREATE TABLE IF NOT EXISTS background_tasks (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        source_run_id TEXT, source_call_id TEXT, kind TEXT NOT NULL,
        title TEXT NOT NULL, command_or_tool TEXT NOT NULL, status TEXT NOT NULL,
        log_path TEXT, result_json TEXT, error TEXT, trace_context_json TEXT,
        cancel_requested_at INTEGER, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
        finished_at INTEGER
    )""",
    "CREATE INDEX IF NOT EXISTS idx_bg_tasks_conv_status ON background_tasks(conversation_id, status, created_at DESC)",
    """CREATE TABLE IF NOT EXISTS skills (
        id TEXT PRIMARY KEY,
        slug TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        source_type TEXT NOT NULL DEFAULT 'local',
        repo_id TEXT,
        repo_url TEXT,
        repo_subpath TEXT,
        branch TEXT,
        commit_sha TEXT,
        remote_sha TEXT,
        content_hash TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS skill_deployments (
        skill_id TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
        target_id TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        sync_mode TEXT NOT NULL DEFAULT 'junction',
        target_path TEXT,
        synced_hash TEXT,
        sync_status TEXT NOT NULL DEFAULT 'synced',
        last_error TEXT,
        updated_at INTEGER NOT NULL,
        PRIMARY KEY (skill_id, target_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_skill_deployments_target ON skill_deployments(target_id, enabled)",
    """CREATE TABLE IF NOT EXISTS skill_repos (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        repo_url TEXT NOT NULL UNIQUE,
        branch TEXT NOT NULL DEFAULT 'main',
        skills_root TEXT NOT NULL DEFAULT '',
        enabled INTEGER NOT NULL DEFAULT 1,
        cached_index_json TEXT,
        last_fetched_at INTEGER,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS skill_ignored_paths (
        target_id TEXT NOT NULL,
        path_hash TEXT NOT NULL,
        raw_path TEXT NOT NULL,
        ignored_at INTEGER NOT NULL,
        PRIMARY KEY (target_id, path_hash)
    )""",
    """CREATE TABLE IF NOT EXISTS bots (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        avatar TEXT NOT NULL DEFAULT 'penguin',
        source_kind TEXT NOT NULL CHECK(source_kind IN ('agent', 'workflow')),
        agent_id TEXT REFERENCES agents(id) ON DELETE SET NULL,
        workflow_id TEXT REFERENCES workflows(id) ON DELETE SET NULL,
        model_id TEXT,
        reasoning_effort TEXT,
        memory_enabled INTEGER NOT NULL DEFAULT 1,
        revision INTEGER NOT NULL DEFAULT 1,
        soul_hash TEXT NOT NULL DEFAULT '',
        memory_hash TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL DEFAULT 'active' CHECK(state IN ('pending', 'active', 'archived', 'corrupted')),
        pending_file_op_json TEXT,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        CHECK(NOT (agent_id IS NOT NULL AND workflow_id IS NOT NULL))
    )""",
    "CREATE INDEX IF NOT EXISTS idx_bots_state ON bots(state, updated_at DESC)",
    """CREATE TABLE IF NOT EXISTS bot_chats (
        conversation_id TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
        bot_id TEXT NOT NULL REFERENCES bots(id) ON DELETE CASCADE,
        is_primary INTEGER NOT NULL DEFAULT 0 CHECK(is_primary IN (0, 1)),
        created_at INTEGER NOT NULL
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_bot_chats_primary ON bot_chats(bot_id) WHERE is_primary = 1",
    "CREATE INDEX IF NOT EXISTS idx_bot_chats_bot ON bot_chats(bot_id, created_at ASC)",
    """CREATE TABLE IF NOT EXISTS bot_group_members (
        group_conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        bot_id TEXT NOT NULL,
        position INTEGER NOT NULL,
        fallback_snapshot_json TEXT,
        PRIMARY KEY (group_conversation_id, bot_id),
        UNIQUE (group_conversation_id, position)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_bot_group_members_bot ON bot_group_members(bot_id)",
    """CREATE TABLE IF NOT EXISTS bot_memory_grants (
        bot_id TEXT NOT NULL REFERENCES bots(id) ON DELETE CASCADE,
        scope_kind TEXT NOT NULL CHECK(scope_kind IN ('group_chat', 'workflow_node')),
        scope_id TEXT NOT NULL,
        node_id TEXT NOT NULL DEFAULT '',
        grant_id TEXT NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        PRIMARY KEY (bot_id, scope_kind, scope_id, node_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_bot_memory_grants_scope ON bot_memory_grants(scope_kind, scope_id, node_id)",
    """CREATE TABLE IF NOT EXISTS bot_run_contexts (
        id TEXT PRIMARY KEY,
        root_run_id TEXT,
        trigger_message_id TEXT,
        conversation_id TEXT REFERENCES conversations(id) ON DELETE CASCADE,
        node_path TEXT NOT NULL DEFAULT '',
        bot_id TEXT NOT NULL,
        bot_name TEXT NOT NULL,
        bot_revision INTEGER NOT NULL,
        soul_hash TEXT NOT NULL,
        memory_hash TEXT NOT NULL DEFAULT '',
        memory_granted INTEGER NOT NULL DEFAULT 0,
        entry_kind TEXT NOT NULL,
        model_id TEXT,
        omitted_memory_count INTEGER NOT NULL DEFAULT 0,
        memory_load_warning TEXT,
        created_at INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_bot_run_contexts_root ON bot_run_contexts(root_run_id, node_path, bot_id)",
    "CREATE INDEX IF NOT EXISTS idx_bot_run_contexts_conv ON bot_run_contexts(conversation_id, created_at DESC)",
    """CREATE TABLE IF NOT EXISTS bot_migrations (
        legacy_conversation_id TEXT PRIMARY KEY,
        kind TEXT NOT NULL CHECK(kind IN ('bot', 'group', 'corrupted')),
        target_bot_id TEXT,
        status TEXT NOT NULL CHECK(status IN ('pending', 'ready', 'corrupted')),
        diff_json TEXT,
        updated_at INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS bot_schema_repairs (
        key TEXT PRIMARY KEY,
        applied_at INTEGER NOT NULL
    )""",
])

FTS_STATEMENTS: list[str] = [
    "CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(content, tokenize='trigram')",
    """CREATE TRIGGER IF NOT EXISTS messages_fts_ai
       AFTER INSERT ON messages
       WHEN new.status != 'streaming'
       BEGIN
         INSERT INTO messages_fts(rowid, content)
         SELECT new.rowid, (
           SELECT GROUP_CONCAT(json_extract(value, '$.content'), ' ')
           FROM json_each(new.parts)
           WHERE json_extract(value, '$.type') = 'text'
         );
       END""",
    """CREATE TRIGGER IF NOT EXISTS messages_fts_au
       AFTER UPDATE ON messages
       WHEN new.status != 'streaming'
       BEGIN
         DELETE FROM messages_fts WHERE rowid = old.rowid;
         INSERT INTO messages_fts(rowid, content)
         SELECT new.rowid, (
           SELECT GROUP_CONCAT(json_extract(value, '$.content'), ' ')
           FROM json_each(new.parts)
           WHERE json_extract(value, '$.type') = 'text'
         );
       END""",
    """CREATE TRIGGER IF NOT EXISTS messages_fts_ad
       AFTER DELETE ON messages
       BEGIN
         DELETE FROM messages_fts WHERE rowid = old.rowid;
       END""",
    """INSERT OR IGNORE INTO messages_fts(rowid, content)
       SELECT m.rowid, (
         SELECT GROUP_CONCAT(json_extract(value, '$.content'), ' ')
         FROM json_each(m.parts)
         WHERE json_extract(value, '$.type') = 'text'
       )
       FROM messages m
       WHERE m.status != 'streaming'""",
]


def _safe_alter(conn: sqlite3.Connection, stmt: str) -> None:
    try:
        conn.execute(stmt)
    except sqlite3.OperationalError as exc:
        if "duplicate column name" in str(exc).lower():
            return
        raise


def _migrate_provider_sessions(conn: sqlite3.Connection) -> None:
    columns = [row[1] for row in conn.execute("PRAGMA table_info(provider_sessions)")]
    if "session_scope_key" in columns:
        return
    conn.execute("SAVEPOINT provider_sessions_scope")
    try:
        conn.execute("ALTER TABLE provider_sessions RENAME TO provider_sessions_legacy")
        conn.execute(PROVIDER_SESSIONS_DDL)
        column_list = ", ".join(columns)
        conn.execute(f"INSERT INTO provider_sessions ({column_list}) SELECT {column_list} FROM provider_sessions_legacy")
        conn.execute("DROP TABLE provider_sessions_legacy")
        conn.execute("CREATE INDEX idx_provider_sessions_conv ON provider_sessions(conversation_id)")
    except BaseException:
        conn.execute("ROLLBACK TO provider_sessions_scope")
        raise
    finally:
        conn.execute("RELEASE provider_sessions_scope")


def bootstrap_database(conn: sqlite3.Connection) -> None:
    for stmt in DDL:
        conn.execute(stmt)

    _safe_alter(conn, "ALTER TABLE agents ADD COLUMN provider_instance_id TEXT REFERENCES provider_instances(id) ON DELETE SET NULL")
    _safe_alter(conn, "ALTER TABLE agents ADD COLUMN provider_options_json TEXT NOT NULL DEFAULT '{}'")

    _safe_alter(conn, "ALTER TABLE app_settings ADD COLUMN allow_cross_conversation_read INTEGER NOT NULL DEFAULT 1")
    _safe_alter(conn, "ALTER TABLE app_settings ADD COLUMN companion_mode TEXT NOT NULL DEFAULT 'off'")
    _safe_alter(conn, "ALTER TABLE app_settings ADD COLUMN mobile_device_token TEXT")
    _safe_alter(conn, "ALTER TABLE app_settings ADD COLUMN deployment_publish_enabled INTEGER NOT NULL DEFAULT 0")
    _safe_alter(conn, "ALTER TABLE app_settings ADD COLUMN deployment_publish_dir TEXT")
    _safe_alter(conn, "ALTER TABLE app_settings ADD COLUMN deployment_public_base_url TEXT")
    _safe_alter(conn, "ALTER TABLE app_settings ADD COLUMN guardrails_config TEXT")
    _safe_alter(conn, "ALTER TABLE app_settings ADD COLUMN workflow_agent_limit INTEGER NOT NULL DEFAULT 3")
    _safe_alter(conn, "ALTER TABLE app_settings ADD COLUMN default_workflow_id TEXT REFERENCES workflows(id) ON DELETE SET NULL")
    if "approval_mode" not in {row[1] for row in conn.execute("PRAGMA table_info(conversations)")}:
        conn.execute("ALTER TABLE conversations ADD COLUMN approval_mode TEXT NOT NULL DEFAULT 'ask'")
        conn.execute("UPDATE conversations SET approval_mode = 'full' WHERE fs_write_approval_mode = 'auto'")
    _safe_alter(conn, "ALTER TABLE conversations ADD COLUMN run_token_budget INTEGER")
    _safe_alter(conn, "ALTER TABLE conversations ADD COLUMN workflow_id TEXT REFERENCES workflows(id) ON DELETE SET NULL")
    _safe_alter(conn, "ALTER TABLE conversations ADD COLUMN is_bot INTEGER NOT NULL DEFAULT 0")
    _safe_alter(conn, "ALTER TABLE conversations ADD COLUMN bot_profile_json TEXT")
    _safe_alter(conn, "ALTER TABLE conversations ADD COLUMN bot_group_json TEXT")
    _safe_alter(conn, "ALTER TABLE messages ADD COLUMN bot_id TEXT")
    _safe_alter(conn, "ALTER TABLE messages ADD COLUMN bot_name TEXT")
    _safe_alter(conn, "ALTER TABLE agent_runs ADD COLUMN bot_member_json TEXT")
    _safe_alter(conn, "ALTER TABLE agent_runs ADD COLUMN bot_context_id TEXT")
    _safe_alter(conn, "ALTER TABLE workflow_runs ADD COLUMN bot_member_json TEXT")
    _safe_alter(conn, "ALTER TABLE workflow_runs ADD COLUMN bot_snapshots_json TEXT")
    _safe_alter(conn, "ALTER TABLE bot_memory_grants ADD COLUMN grant_id TEXT NOT NULL DEFAULT ''")
    conn.execute(
        "UPDATE bot_memory_grants SET grant_id = 'bmg_' || lower(hex(randomblob(8))) WHERE COALESCE(grant_id, '') = ''"
    )
    _safe_alter(conn, "ALTER TABLE conversations ADD COLUMN runtime_overrides_json TEXT NOT NULL DEFAULT '{}'")
    _safe_alter(conn, "ALTER TABLE workflows ADD COLUMN webhook_token TEXT")
    _safe_alter(conn, "ALTER TABLE workflows ADD COLUMN last_scheduled_at INTEGER")
    _safe_alter(conn, "ALTER TABLE workflow_runs ADD COLUMN parent_workflow_run_id TEXT REFERENCES workflow_runs(id) ON DELETE SET NULL")
    _safe_alter(conn, "ALTER TABLE workflow_node_runs ADD COLUMN gate_json TEXT")
    _migrate_provider_sessions(conn)
    _safe_alter(conn, "ALTER TABLE run_signals ADD COLUMN workflow_request_id TEXT")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_workflow_approval_request ON run_signals(workflow_request_id)")
    if "state" not in {row[1] for row in conn.execute("PRAGMA table_info(agent_runs)")}:
        conn.execute("ALTER TABLE agent_runs ADD COLUMN state TEXT NOT NULL DEFAULT 'running'")
        conn.execute("UPDATE agent_runs SET state = status WHERE status != 'running'")
    _safe_alter(conn, "ALTER TABLE app_settings ADD COLUMN allow_cross_conversation_write INTEGER NOT NULL DEFAULT 0")
    _safe_alter(conn, "ALTER TABLE run_message_queue ADD COLUMN agent_delivery_json TEXT")
    for column in (
        "input_attachment_ids_json TEXT", "worktree_path TEXT", "delegate_scope TEXT", "output_schema_json TEXT", "structured_output_json TEXT",
        "stop_reason TEXT", "request_id TEXT", "checkpoint_json TEXT", "trace_context_json TEXT",
        "restart_count INTEGER NOT NULL DEFAULT 0", "wake_at INTEGER", "override_prompt TEXT",
        "parent_queue_run_id TEXT", "waiting_signal_key TEXT", "rollback_snapshot_json TEXT", "paused_at INTEGER",
    ):
        _safe_alter(conn, f"ALTER TABLE agent_runs ADD COLUMN {column}")
    for column in ("root_task_id TEXT", "isolation TEXT NOT NULL DEFAULT 'shared'", "worktree_path TEXT", "worktree_branch TEXT",
                   "worktree_base_commit TEXT", "worktree_result_json TEXT"):
        _safe_alter(conn, f"ALTER TABLE delegated_tasks ADD COLUMN {column}")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_request ON agent_runs(conversation_id, request_id)")

    for stmt in FTS_STATEMENTS:
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            # FTS5 may be unavailable in some custom SQLite builds; LIKE fallback still works
            pass

    existing = conn.execute("SELECT 1 FROM agents WHERE is_builtin = 1 LIMIT 1").fetchone()
    if not existing:
        builtins = get_builtin_agents()
        conn.executemany(
            """INSERT INTO agents (
                id, name, avatar, description, capabilities, system_prompt,
                adapter_name, model_provider, model_id, api_key, api_base_url,
                tool_names, is_builtin, is_orchestrator, supports_vision, created_at
            ) VALUES (
                :id, :name, :avatar, :description, :capabilities, :system_prompt,
                :adapter_name, :model_provider, :model_id, :api_key, :api_base_url,
                :tool_names, :is_builtin, :is_orchestrator, :supports_vision, :created_at
            )""",
            [
                {
                    "id": a["id"],
                    "name": a["name"],
                    "avatar": a["avatar"],
                    "description": a["description"],
                    "capabilities": json.dumps(a["capabilities"], ensure_ascii=False),
                    "system_prompt": a["systemPrompt"],
                    "adapter_name": a["adapterName"],
                    "model_provider": a["modelProvider"],
                    "model_id": a["modelId"],
                    "api_key": a["apiKey"],
                    "api_base_url": a["apiBaseUrl"],
                    "tool_names": json.dumps(a["toolNames"], ensure_ascii=False),
                    "is_builtin": 1 if a["isBuiltin"] else 0,
                    "is_orchestrator": 1 if a["isOrchestrator"] else 0,
                    "supports_vision": 1 if a["supportsVision"] else 0,
                    "created_at": a["createdAt"],
                }
                for a in builtins
            ],
        )
    legacy_lead = conn.execute(
        "SELECT tool_names FROM agents WHERE id = 'ag_orchestrator' AND is_builtin = 1 AND is_orchestrator = 1"
    ).fetchone()
    if legacy_lead:
        try:
            saved_tools = json.loads(legacy_lead[0])
        except json.JSONDecodeError:
            saved_tools = None
        legacy_read_tools = ["ask_user", "fs_list", "fs_read", "read_attachment", "read_artifact"]
        if saved_tools in (["plan_tasks", *legacy_read_tools], ["delegate_task", *legacy_read_tools]):
            conn.execute(
                "UPDATE agents SET tool_names = ? WHERE id = 'ag_orchestrator'",
                (json.dumps(WORKSPACE_TOOL_NAMES),),
            )
    for row in conn.execute("SELECT id, tool_names FROM agents WHERE is_builtin = 1").fetchall():
        tools = json.loads(row["tool_names"] if isinstance(row, sqlite3.Row) else row[1])
        additions = []
        if "read_artifact" in tools:
            additions.extend((*OUTPUT_TOOL_NAMES, "send_to_agent"))
            if row[0] == "ag_orchestrator":
                additions.extend(TASK_TOOL_NAMES)
        if "bash" in tools:
            additions.extend(("list_background_tasks", "cancel_background_task"))
        if "fs_read" in tools or "fs_list" in tools:
            additions.extend(("fs_glob", "fs_grep"))
        updated = list(dict.fromkeys([*tools, *additions]))
        if updated != tools:
            conn.execute("UPDATE agents SET tool_names = ? WHERE id = ?", (json.dumps(updated), row[0]))
    user_version = conn.execute("PRAGMA user_version").fetchone()[0]
    if user_version < 1:
        conn.execute("UPDATE agents SET supports_vision = 1 WHERE adapter_name = 'external' AND supports_vision = 0")
        conn.execute("PRAGMA user_version = 1")
    conn.commit()
