from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Literal

if TYPE_CHECKING:
    from app.observability import Observation


OUTPUT_TOOL_NAMES = ("list_agent_runs", "read_agent_output", "wait_agent_run")
TASK_TOOL_NAMES = ("task_status", "task_cancel", "worktree_cleanup", "list_pending_requests", "respond_pending_request")
WORKSPACE_TOOL_NAMES = (
    *OUTPUT_TOOL_NAMES, *TASK_TOOL_NAMES, "send_to_agent", "submit_output",
    "write_artifact", "read_artifact", "deploy_artifact", "deploy_workspace",
    "read_attachment", "fs_list", "fs_read", "fs_glob", "fs_grep", "fs_write", "bash", "ask_user",
    "list_background_tasks", "cancel_background_task",
)


@dataclass
class ToolContext:
    conversation_id: str
    workspace_path: str
    agent_id: str
    run_id: str
    abort_event: asyncio.Event
    delegate_task: DelegationHandler | None = None
    message_id: str | None = None
    approval_checked: bool = False
    allow_approval_edits: bool = True
    step_id: str | None = None
    call_id: str | None = None
    observation: Observation | None = None


@dataclass
class ToolResult:
    ok: bool
    value: Any = None
    error: str | None = None


DelegationHandler = Callable[[dict[str, Any], str], Awaitable[ToolResult]]


ToolHandler = Callable[[dict[str, Any], ToolContext], Awaitable[ToolResult]]


@dataclass
class ToolDefinition:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler
    replay_policy: Literal["safe", "unsafe"] = "unsafe"
