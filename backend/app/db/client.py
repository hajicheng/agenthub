from __future__ import annotations

import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.config import get_data_dir, get_db_path, get_workspaces_root
from app.db.bootstrap import bootstrap_database

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None
logger = logging.getLogger(__name__)


def _recover_sandbox_paths(conn: sqlite3.Connection) -> None:
    rows = conn.execute("SELECT conversation_id, root_path FROM workspaces WHERE mode = 'sandbox'").fetchall()
    with conn:
        for row in rows:
            try:
                if Path(row["root_path"]).is_dir():
                    continue
                workspaces_root = get_workspaces_root()
                current = workspaces_root / row["conversation_id"]
                if current.parent != workspaces_root or current.resolve() != current:
                    continue
                current.mkdir(mode=0o700, parents=True, exist_ok=True)
                conn.execute(
                    "UPDATE workspaces SET root_path = ? WHERE conversation_id = ?",
                    (str(current), row["conversation_id"]),
                )
            except (OSError, ValueError, RuntimeError) as exc:
                logger.warning("Sandbox directory recovery failed for %s (%s)", row["conversation_id"], type(exc).__name__)


def init_db(db_path: str | None = None) -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is not None and db_path is None:
            return _conn
        if db_path is None:
            data_dir = get_data_dir()
            data_dir.mkdir(parents=True, exist_ok=True)
            target = str(get_db_path())
        else:
            target = db_path

        conn = sqlite3.connect(target, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        bootstrap_database(conn)
        if db_path is None:
            _recover_sandbox_paths(conn)
            from app.services.bot_migration import migrate_legacy_bots
            migrate_legacy_bots(conn)
        _conn = conn
        return conn


def get_conn() -> sqlite3.Connection:
    if _conn is None:
        return init_db()
    return _conn


def close_db() -> None:
    global _conn
    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None


def stored_trace_secrets(db: sqlite3.Connection | None = None, *, min_env_length: int = 1) -> tuple[str, ...]:
    with _lock:
        if db is None:
            db = _conn
        if db is None:
            return ()
        app = db.execute("SELECT anthropic_api_key, openai_api_key, deepseek_api_key, ark_api_key, mobile_device_token FROM app_settings").fetchall()
        agents = db.execute("SELECT api_key FROM agents WHERE api_key IS NOT NULL").fetchall()
        providers = db.execute("SELECT api_key,env_json FROM provider_instances").fetchall()
        values = [value for row in (*app, *agents) for value in row]
        for key, env_json in providers:
            values.append(key)
            values.extend(v for v in parse_json(env_json, {}).values() if isinstance(v, str) and len(v) >= min_env_length)
        return tuple(value for value in values if isinstance(value, str) and value)


@contextmanager
def db_tx() -> Iterator[sqlite3.Connection]:
    conn = get_conn()
    with _lock:
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


@contextmanager
def db_read() -> Iterator[sqlite3.Connection]:
    conn = get_conn()
    with _lock:
        yield conn


def parse_json(raw: Any, default: Any = None) -> Any:
    if raw is None:
        return default
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def row_to_agent(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "avatar": row["avatar"],
        "description": row["description"],
        "capabilities": parse_json(row["capabilities"], []),
        "systemPrompt": row["system_prompt"],
        "adapterName": row["adapter_name"],
        "providerInstanceId": row["provider_instance_id"],
        "providerOptions": parse_json(row["provider_options_json"], {}),
        "modelProvider": row["model_provider"],
        "modelId": row["model_id"],
        "apiKey": row["api_key"],
        "apiBaseUrl": row["api_base_url"],
        "toolNames": parse_json(row["tool_names"], []),
        "isBuiltin": bool(row["is_builtin"]),
        "isOrchestrator": bool(row["is_orchestrator"]),
        "supportsVision": bool(row["supports_vision"]),
        "createdAt": row["created_at"],
    }


def row_to_conversation(row: sqlite3.Row, ws_mode: str = "sandbox", ws_bound_path: str | None = None) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "mode": row["mode"],
        "agentIds": parse_json(row["agent_ids"], []),
        "pinnedMessageIds": parse_json(row["pinned_message_ids"], []),
        "bookmarkedMessageIds": parse_json(row["bookmarked_message_ids"], []),
        "archived": bool(row["archived"]),
        "pinnedAt": row["pinned_at"],
        "fsWriteApprovalMode": row["fs_write_approval_mode"],
        "approvalMode": row["approval_mode"],
        "runTokenBudget": row["run_token_budget"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "workspaceMode": ws_mode,
        "workspaceBoundPath": ws_bound_path,
        "workflowId": row["workflow_id"],
        "isBot": bool(row["is_bot"]),
        "botGroup": parse_json(row["bot_group_json"]) if row["is_bot"] else None,
        "botProfile": parse_json(row["bot_profile_json"]) if row["is_bot"] else None,
        "runtimeOverrides": parse_json(row["runtime_overrides_json"], {}) if "runtime_overrides_json" in row.keys() else {},
    }


def row_to_message(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "conversationId": row["conversation_id"],
        "role": row["role"],
        "agentId": row["agent_id"],
        "botId": row["bot_id"] if "bot_id" in row.keys() else None,
        "botName": row["bot_name"] if "bot_name" in row.keys() else None,
        "parts": parse_json(row["parts"], []),
        "status": row["status"],
        "parentMessageId": row["parent_message_id"],
        "mentionedAgentIds": parse_json(row["mentioned_agent_ids"], []),
        "runId": row["run_id"],
        "parentRunId": row["parent_run_id"] if "parent_run_id" in row.keys() else None,
        "usage": parse_json(row["usage"], None),
        "createdAt": row["created_at"],
    }


def row_to_artifact(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "conversationId": row["conversation_id"],
        "type": row["type"],
        "title": row["title"],
        "content": parse_json(row["content"], {}),
        "version": row["version"],
        "parentArtifactId": row["parent_artifact_id"],
        "createdByAgentId": row["created_by_agent_id"],
        "createdAt": row["created_at"],
    }


def row_to_workspace(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "conversationId": row["conversation_id"],
        "rootPath": row["root_path"],
        "mode": row["mode"],
        "boundPath": row["bound_path"],
        "createdAt": row["created_at"],
    }


def row_to_attachment(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "conversationId": row["conversation_id"],
        "kind": row["kind"],
        "fileName": row["file_name"],
        "filePath": row["file_path"],
        "size": row["size"],
        "mimeType": row["mime_type"],
        "createdAt": row["created_at"],
    }


def execution_phase(checkpoint: dict[str, Any]) -> str | None:
    if checkpoint.get("batch"):
        return "tool"
    if checkpoint.get("model") is not None:
        return "model"
    return None


def row_to_run(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "conversationId": row["conversation_id"],
        "agentId": row["agent_id"],
        "triggerMessageId": row["trigger_message_id"],
        "status": row["status"],
        "error": row["error"],
        "parentRunId": row["parent_run_id"],
        "usage": parse_json(row["usage"], None),
        "startedAt": row["started_at"],
        "finishedAt": row["finished_at"],
        "state": row["state"],
        "phase": execution_phase(parse_json(row["checkpoint_json"], {})),
        "stopReason": row["stop_reason"],
        "restartCount": row["restart_count"],
        "wakeAt": row["wake_at"],
        "resumable": row["state"] == "paused" or (row["state"] == "interrupted" and bool(row["checkpoint_json"]) and row["stop_reason"] != "restart_limit"),
        "canRollback": bool(row["rollback_snapshot_json"]),
        "pausedAt": row["paused_at"],
        "hasStructuredOutput": row["structured_output_json"] is not None,
        "workflowNodeRunId": row["request_id"].split(":", 1)[1] if (row["request_id"] or "").startswith("workflow:") else None,
    }


def row_to_settings(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "anthropicApiKey": row["anthropic_api_key"],
        "anthropicBaseUrl": row["anthropic_base_url"],
        "openaiApiKey": row["openai_api_key"],
        "deepseekApiKey": row["deepseek_api_key"],
        "arkApiKey": row["ark_api_key"],
        "companionMode": row["companion_mode"],
        "mobileDeviceToken": row["mobile_device_token"],
        "deploymentPublishEnabled": bool(row["deployment_publish_enabled"]),
        "deploymentPublishDir": row["deployment_publish_dir"],
        "deploymentPublicBaseUrl": row["deployment_public_base_url"],
        "guardrailsConfig": parse_json(row["guardrails_config"], None),
        "allowCrossConversationWrite": bool(row["allow_cross_conversation_write"]),
        "allowCrossConversationRead": bool(row["allow_cross_conversation_read"]),
        "workflowAgentLimit": row["workflow_agent_limit"],
        "defaultWorkflowId": row["default_workflow_id"],
        "updatedAt": row["updated_at"],
    }
