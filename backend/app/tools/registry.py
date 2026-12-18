from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from pypdf import PdfReader

from app.ids import new_deployment_id
from app.observability import trace_step
from app.services.artifact_content import build_artifact_content, describe_artifact_content_error
from app.services.artifact_service import create_artifact, get_artifact
from app.services.attachment_service import get_attachment, get_attachment_absolute_path
from app.services.conversation_service import get_conversation
from app.services.deployment_service import (
    create_local_static_deployment,
    create_workspace_static_deployment,
)
from app.sandbox import get_sandbox_for_workspace
from app.services.fs_service import (
    get_workspace_for_conversation,
    workspace_for_worktree,
    read_if_exists,
)
from app.services.pending_stores import pending_questions, pending_writes
from app.services.platform import IS_WINDOWS
from app.services.security import find_banned_pattern, sandbox_command_error
from app.services.workspace_utils import assert_path_within_workspace, get_effective_cwd
from app.tools.output_tools import output_tools
from app.tools.types import TASK_TOOL_NAMES, ToolContext, ToolDefinition, ToolResult

def _tool_workspace(ctx: ToolContext) -> dict | None:
    workspace = get_workspace_for_conversation(ctx.conversation_id)
    return workspace_for_worktree(workspace, ctx.conversation_id, ctx.run_id, cwd=ctx.workspace_path)


async def _write_artifact_handler(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    art_type = str(args.get("type") or "").strip()
    title = str(args.get("title") or "").strip()
    raw_content = args.get("content")
    parent_id = args.get("parentArtifactId")

    if art_type not in ("web_app", "document", "image", "ppt", "diagram"):
        return ToolResult(ok=False, error=f"Unsupported artifact type: {art_type}")
    if not title:
        return ToolResult(ok=False, error="title is required")

    content = build_artifact_content(art_type, raw_content)
    if not content:
        err = describe_artifact_content_error(art_type, raw_content)
        return ToolResult(ok=False, error=err or f"Invalid content for {art_type}")

    version = 1
    if parent_id:
        parent = get_artifact(str(parent_id))
        if parent and parent["conversationId"] == ctx.conversation_id:
            version = parent["version"] + 1
        else:
            parent_id = None

    art = create_artifact(
        conversation_id=ctx.conversation_id,
        art_type=art_type,
        title=title,
        content=content,
        created_by_agent_id=ctx.agent_id,
        parent_artifact_id=parent_id,
        version=version,
    )
    res: dict[str, Any] = {
        "artifactId": art["id"],
        "type": art["type"],
        "title": art["title"],
        "version": art["version"],
    }
    if args.get("outputKey"):
        res["outputKey"] = args["outputKey"]
    return ToolResult(ok=True, value=res)


async def _read_artifact_handler(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    art_id = str(args.get("artifactId") or "").strip()
    if not art_id:
        return ToolResult(ok=False, error="artifactId is required")
    art = get_artifact(art_id)
    if not art or art["conversationId"] != ctx.conversation_id:
        return ToolResult(ok=False, error=f"Artifact not found: {art_id}")
    return ToolResult(ok=True, value=art)


async def _deploy_artifact_handler(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    art_id = str(args.get("artifactId") or "").strip()
    if not art_id:
        return ToolResult(ok=False, error="artifactId is required")
    art = get_artifact(art_id)
    if not art or art["conversationId"] != ctx.conversation_id:
        return ToolResult(ok=False, error=f"Artifact not found: {art_id}")
    if art["type"] != "web_app":
        return ToolResult(ok=False, error="Only web_app artifacts can be deployed")
    dep = create_local_static_deployment(
        dep_id=new_deployment_id(),
        artifact_id=art["id"],
        title=art["title"],
        version=art["version"],
        content=art["content"],
    )
    return ToolResult(ok=True, value=dep)


async def _deploy_workspace_handler(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    ws = _tool_workspace(ctx)
    if not ws:
        return ToolResult(ok=False, error="Workspace not found")
    rel_dir = str(args.get("path") or "dist").strip()
    title = str(args.get("title") or rel_dir).strip()
    entry = args.get("entry")
    try:
        abs_dir = assert_path_within_workspace(ws, rel_dir)
        dep = create_workspace_static_deployment(
            dep_id=new_deployment_id(),
            title=title,
            source_dir=abs_dir,
            workspace_root=get_effective_cwd(ws),
            workspace_path=rel_dir,
            entry=str(entry) if entry else None,
        )
        return ToolResult(ok=True, value=dep)
    except Exception as exc:
        return ToolResult(ok=False, error=str(exc))


async def _read_attachment_handler(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    att_id = str(args.get("attachmentId") or "").strip()
    if not att_id:
        return ToolResult(ok=False, error="attachmentId is required")
    att = get_attachment(att_id)
    if not att or att["conversationId"] != ctx.conversation_id:
        return ToolResult(ok=False, error=f"Attachment not found: {att_id}")
    abs_path = get_attachment_absolute_path(att_id)
    if not abs_path:
        return ToolResult(ok=False, error="Attachment file missing on disk")
    if att["mimeType"] == "application/pdf":
        try:
            reader = PdfReader(abs_path)
            text = "\n\n".join((p.extract_text() or "") for p in reader.pages)
            return ToolResult(ok=True, value={"fileName": att["fileName"], "content": text[:50_000]})
        except Exception as exc:
            return ToolResult(ok=False, error=f"Failed to parse PDF: {exc}")
    if att["kind"] == "image":
        return ToolResult(
            ok=True,
            value={"fileName": att["fileName"], "mimeType": att["mimeType"], "size": att["size"], "note": "Image metadata only. Ask the user to resend with vision enabled if the image is unavailable."},
        )
    try:
        text = Path(abs_path).read_text(encoding="utf-8", errors="replace")
        return ToolResult(ok=True, value={"fileName": att["fileName"], "content": text[:50_000]})
    except Exception as exc:
        return ToolResult(ok=False, error=str(exc))


def _optional_arg(args: dict[str, Any], name: str, default: Any) -> Any:
    value = args.get(name)
    return default if value is None else value


async def _fs_glob_handler(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    ws = _tool_workspace(ctx)
    if not ws:
        return ToolResult(False, error="Workspace not found")
    try:
        result = await asyncio.to_thread(
            get_sandbox_for_workspace(ws).glob, args.get("pattern"), _optional_arg(args, "path", ""),
            max_results=_optional_arg(args, "maxResults", 200),
        )
        return ToolResult(True, value=result)
    except (OSError, ValueError, TypeError) as exc:
        return ToolResult(False, error=str(exc))


async def _fs_grep_handler(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    ws = _tool_workspace(ctx)
    if not ws:
        return ToolResult(False, error="Workspace not found")
    try:
        result = await asyncio.to_thread(
            get_sandbox_for_workspace(ws).grep, args.get("pattern"), _optional_arg(args, "path", ""),
            max_results=_optional_arg(args, "maxResults", 100), include=args.get("include"),
            literal=_optional_arg(args, "literal", False), case_sensitive=_optional_arg(args, "caseSensitive", True),
        )
        return ToolResult(True, value=result)
    except (OSError, ValueError, TypeError) as exc:
        return ToolResult(False, error=str(exc))


async def _fs_list_handler(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    ws = _tool_workspace(ctx)
    if not ws:
        return ToolResult(ok=False, error="Workspace not found")
    target = str(args.get("path") or "")
    try:
        return ToolResult(ok=True, value=get_sandbox_for_workspace(ws).list_dir(target, max_depth=_optional_arg(args, "maxDepth", 1)))
    except Exception as exc:
        return ToolResult(ok=False, error=str(exc))


async def _fs_read_handler(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    ws = _tool_workspace(ctx)
    if not ws:
        return ToolResult(ok=False, error="Workspace not found")
    target = str(args.get("path") or "").strip()
    if not target:
        return ToolResult(ok=False, error="path is required")
    try:
        return ToolResult(ok=True, value=get_sandbox_for_workspace(ws).read_file(
            target, start_line=args.get("startLine"), end_line=args.get("endLine")))
    except Exception as exc:
        return ToolResult(ok=False, error=str(exc))


async def _fs_write_handler(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    ws = _tool_workspace(ctx)
    if not ws:
        return ToolResult(ok=False, error="Workspace not found")
    target = str(args.get("path") or "").strip()
    content = args.get("content")
    if not target or not isinstance(content, str):
        return ToolResult(ok=False, error="path and content are required")
    try:
        abs_path = assert_path_within_workspace(ws, target)
    except Exception as exc:
        return ToolResult(ok=False, error=str(exc))

    conv = get_conversation(ctx.conversation_id)
    approval_mode = (conv or {}).get("fsWriteApprovalMode", "review")
    if approval_mode == "review" and not ctx.approval_checked:
        old_content = read_if_exists(ws, target)
        _, fut = pending_writes.register(
            conversation_id=ctx.conversation_id,
            agent_id=ctx.agent_id,
            run_id=ctx.run_id,
            path=target,
            absolute_path=abs_path,
            old_content=old_content,
            new_content=content,
        )
        approved = await fut
        if not approved:
            return ToolResult(ok=False, error="User rejected the file write")

    try:
        res = get_sandbox_for_workspace(ws).write_file(target, content)
        return ToolResult(ok=True, value=res)
    except Exception as exc:
        return ToolResult(ok=False, error=str(exc))


async def _bash_handler(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    command = str(args.get("command") or "").strip()
    if not command:
        return ToolResult(False, error="command is required")
    banned = find_banned_pattern(command)
    if banned is not None:
        return ToolResult(False, error=f"Command blocked by security policy: {banned.pattern}")
    ws = _tool_workspace(ctx)
    if not ws:
        return ToolResult(False, error="Workspace not found")
    if error := sandbox_command_error(command, ws.get("mode")):
        return ToolResult(False, error=error)
    if not ctx.approval_checked:
        from app.services.hitl_approval import requires_bash_approval
        from app.services.pending_stores import pending_bash_commands

        if requires_bash_approval(command):
            _, approval = pending_bash_commands.register(
                conversation_id=ctx.conversation_id, agent_id=ctx.agent_id, run_id=ctx.run_id,
                command=command, cwd=get_effective_cwd(ws), reason="关键命令需要人工批准",
            )
            if not await approval:
                return ToolResult(False, error="User rejected the command")
    timeout = min(max(int(args.get("timeoutMs") or 30_000) / 1000, 1), 86400)
    return await get_sandbox_for_workspace(ws).execute_command(command, timeout=timeout, ctx=ctx)


async def _list_background_tasks(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    from app.services.background_task_service import background_task_service

    tasks = background_task_service.list(ctx.conversation_id, active_only=args.get("activeOnly") is True)
    if ctx.observation:
        ctx.observation.extra_metadata["active_count"] = sum(task["status"] in ("running", "input_required") for task in tasks)
    return ToolResult(True, {"tasks": tasks})


async def _cancel_background_task(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    from app.services.background_task_service import background_task_service

    task_id = args.get("taskId")
    if not task_id:
        active = background_task_service.list(ctx.conversation_id, active_only=True)
        if len(active) != 1:
            return ToolResult(False, error="taskId is required unless exactly one task is active")
        task_id = active[0]["id"]
    try:
        task = await background_task_service.cancel(ctx.conversation_id, str(task_id), trigger="agent_tool")
        return ToolResult(True, {"task": task})
    except LookupError as exc:
        return ToolResult(False, error=str(exc))


async def _delegate_task_handler(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    delegate = ctx.delegate_task
    if delegate is None or ctx.message_id is None:
        return ToolResult(ok=False, error="Only the lead can delegate, once per model response.")
    dispatch = ctx.message_id
    if ctx.call_id:
        dispatch += "." + ctx.call_id
    return await delegate(args, dispatch)


async def _ask_user_handler(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    questions = args.get("questions")
    if not isinstance(questions, list) or not questions:
        return ToolResult(ok=False, error="questions must be a non-empty list")
    _, fut = pending_questions.register(
        conversation_id=ctx.conversation_id,
        agent_id=ctx.agent_id,
        run_id=ctx.run_id,
        questions=questions,
    )
    answers = await fut
    if answers is None:
        return ToolResult(ok=False, error="User cancelled the question")
    return ToolResult(ok=True, value={"answers": answers})


async def _report_task_result_handler(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    status = args.get("status")
    summary = args.get("summary")
    if status not in ("complete", "failed", "blocked") or not isinstance(summary, str):
        return ToolResult(ok=False, error="status (complete|failed|blocked) and summary are required")
    return ToolResult(ok=True, value={"report": args})


async def _read_skill_handler(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    from app.services.skill_runtime import read_enabled_skill

    slug = str(args.get("slug") or "").strip()
    if not slug:
        return ToolResult(ok=False, error="slug is required")
    file_path = args.get("file")
    try:
        value = read_enabled_skill(
            slug,
            str(file_path) if file_path else None,
            agent_id=ctx.agent_id,
        )
        return ToolResult(ok=True, value=value)
    except (LookupError, FileNotFoundError, ValueError) as exc:
        return ToolResult(ok=False, error=str(exc))


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolDefinition] = {}
        self._register_builtins()

    def _register_builtins(self) -> None:
        defs = [
            ToolDefinition(
                name="list_background_tasks", description="List background tasks in this conversation.",
                parameters={"type": "object", "properties": {"activeOnly": {"type": "boolean"}}},
                handler=_list_background_tasks, replay_policy="safe",
            ),
            ToolDefinition(
                name="cancel_background_task", description="Cancel a background task in this conversation.",
                parameters={"type": "object", "properties": {"taskId": {"type": "string"}}},
                handler=_cancel_background_task, replay_policy="safe",
            ),
            ToolDefinition(
                name="write_artifact",
                description="Create a previewable artifact (web_app, document, image, ppt, diagram) in the current conversation.",
                parameters={
                    "type": "object",
                    "properties": {
                        "type": {"type": "string", "enum": ["web_app", "document", "image", "ppt", "diagram"]},
                        "title": {"type": "string"},
                        "content": {},
                        "parentArtifactId": {"type": "string"},
                        "outputKey": {"type": "string"},
                    },
                    "required": ["type", "title", "content"],
                },
                handler=_write_artifact_handler,
            ),
            ToolDefinition(
                name="read_artifact",
                description="Read an existing artifact in the current conversation by artifactId.",
                parameters={
                    "type": "object",
                    "properties": {"artifactId": {"type": "string"}},
                    "required": ["artifactId"],
                },
                handler=_read_artifact_handler,
                replay_policy="safe",
            ),
            ToolDefinition(
                name="deploy_artifact",
                description="Deploy a web_app artifact to a local static preview path.",
                parameters={
                    "type": "object",
                    "properties": {"artifactId": {"type": "string"}},
                    "required": ["artifactId"],
                },
                handler=_deploy_artifact_handler,
            ),
            ToolDefinition(
                name="deploy_workspace",
                description="Deploy a built static directory (e.g. dist, build, out) from the workspace.",
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "title": {"type": "string"},
                        "entry": {"type": "string"},
                    },
                    "required": ["path"],
                },
                handler=_deploy_workspace_handler,
            ),
            ToolDefinition(
                name="read_attachment",
                description="Read a user-uploaded attachment in the current conversation by attachmentId.",
                parameters={
                    "type": "object",
                    "properties": {"attachmentId": {"type": "string"}},
                    "required": ["attachmentId"],
                },
                handler=_read_attachment_handler,
                replay_policy="safe",
            ),
            ToolDefinition(
                name="fs_glob",
                description="Find workspace files matching a relative glob, e.g. **/*.py.",
                parameters={"type": "object", "required": ["pattern"], "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string"},
                    "maxResults": {"type": "integer"},
                }},
                handler=_fs_glob_handler,
                replay_policy="safe",
            ),
            ToolDefinition(
                name="fs_grep",
                description="Find matching lines in workspace text files.",
                parameters={"type": "object", "required": ["pattern"], "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string"},
                    "include": {"type": "string"},
                    "literal": {"type": "boolean"},
                    "caseSensitive": {"type": "boolean"},
                    "maxResults": {"type": "integer"},
                }},
                handler=_fs_grep_handler,
                replay_policy="safe",
            ),
            ToolDefinition(
                name="fs_list",
                description="List files and directories in the workspace.",
                parameters={
                    "type": "object",
                    "properties": {"path": {"type": "string"}, "maxDepth": {"type": "integer", "minimum": 1, "maximum": 3}},
                },
                handler=_fs_list_handler,
                replay_policy="safe",
            ),
            ToolDefinition(
                name="fs_read",
                description="Read a file inside the workspace.",
                parameters={
                    "type": "object",
                    "properties": {"path": {"type": "string"}, "startLine": {"type": "integer", "minimum": 1},
                                   "endLine": {"type": "integer", "minimum": 1}},
                    "required": ["path"],
                },
                handler=_fs_read_handler,
                replay_policy="safe",
            ),
            ToolDefinition(
                name="fs_write",
                description="Write a file inside the workspace, subject to the conversation's tool approval settings.",
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["path", "content"],
                },
                handler=_fs_write_handler,
            ),
            ToolDefinition(
                name="bash",
                description=(
                    "Run a command inside the workspace with Windows PowerShell 5.1. "
                    "Use PowerShell syntax. For conditional execution, use if ($?) or "
                    "check $LASTEXITCODE after a native command."
                    if IS_WINDOWS else "Run a shell command inside the workspace."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "command": {"type": "string"},
                        "timeoutMs": {"type": "integer"},
                    },
                    "required": ["command"],
                },
                handler=_bash_handler,
            ),
            ToolDefinition(
                name="delegate_task",
                description="Delegate one worker assignment. Default sync waits up to 45s. Use async for independent parallel tasks.",
                parameters={
                    "type": "object",
                    "properties": {
                        "agentId": {"type": "string", "description": "ID of an available worker in this conversation"},
                        "task": {"type": "string", "description": "Self-contained assignment, including expected outcomes"},
                        "mode": {"type": "string", "enum": ["sync", "async"], "default": "sync"},
                        "isolation": {"type": "string", "enum": ["shared", "worktree"], "default": "shared"},
                        "worktreeBaseRef": {"type": "string", "minLength": 1, "description": "Local Git ref, defaults to HEAD"},
                        "timeoutMs": {"type": "integer", "minimum": 1, "maximum": 45000, "default": 45000},
                        "outputSchema": {"type": "object", "description": "Draft 2020-12 schema for submit_output"},
                        "attachmentIds": {"type": "array", "items": {"type": "string"}, "description": "Conversation attachments, defaults to trigger attachments. Pass [] to exclude."},
                        "artifactIds": {"type": "array", "items": {"type": "string"}, "description": "Conversation artifacts the worker should use"},
                    },
                    "required": ["agentId", "task"],
                    "additionalProperties": False,
                },
                handler=_delegate_task_handler,
            ),
            ToolDefinition(
                name="ask_user",
                description="Ask the user structured multiple-choice questions.",
                parameters={
                    "type": "object",
                    "properties": {
                        "questions": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "question": {"type": "string"},
                                    "header": {"type": "string"},
                                    "options": {
                                        "type": "array",
                                        "items": {
                                            "type": "object",
                                            "properties": {
                                                "label": {"type": "string"},
                                                "description": {"type": "string"},
                                            },
                                            "required": ["label"],
                                        },
                                    },
                                    "multiSelect": {"type": "boolean"},
                                },
                                "required": ["question", "header", "options"],
                            },
                        }
                    },
                    "required": ["questions"],
                },
                handler=_ask_user_handler,
            ),
            ToolDefinition(
                name="report_task_result",
                description="Report the final structured result of a dispatched task.",
                parameters={
                    "type": "object",
                    "properties": {
                        "status": {"type": "string", "enum": ["complete", "failed", "blocked"]},
                        "summary": {"type": "string"},
                    },
                    "required": ["status", "summary"],
                },
                handler=_report_task_result_handler,
                replay_policy="safe",
            ),
            ToolDefinition(
                name="read_skill",
                description="Read an enabled AgentHub skill's SKILL.md instructions or a bundled reference file.",
                parameters={
                    "type": "object",
                    "properties": {
                        "slug": {"type": "string", "description": "Skill slug from <available_skills>"},
                        "file": {"type": "string", "description": "Optional relative file path inside the skill directory (e.g. references/guide.md)"},
                    },
                    "required": ["slug"],
                },
                handler=_read_skill_handler,
                replay_policy="safe",
            ),
        ]
        defs.extend(output_tools())
        for d in defs:
            self._tools[d.name] = d

    def resolve(self, names: list[str], *, can_delegate: bool = False) -> list[ToolDefinition]:
        tools = [self._tools[name] for name in names if name in self._tools and name != "delegate_task"
                 and (can_delegate or name not in TASK_TOOL_NAMES)]
        if can_delegate:
            tools.append(self._tools["delegate_task"])
        return tools

    def replay_policy(self, name: str) -> str:
        tool = self._tools.get(name)
        return tool.replay_policy if tool else "unsafe"

    async def execute(self, name: str, args: Any, ctx: ToolContext) -> ToolResult:
        from app.runner.durable_runtime import RunSuspended

        tool = self._tools.get(name)
        if not tool:
            return ToolResult(ok=False, error=f"Unknown tool: {name}")
        if not isinstance(args, dict):
            args = {}
        with trace_step(
            f"tool.{tool.name}", as_type="tool", input=args, abort_event=ctx.abort_event,
            conversation_id=ctx.conversation_id,
            metadata={"run_id": ctx.run_id, "call_id": ctx.call_id, "step_id": ctx.step_id,
                      "replay_policy": tool.replay_policy},
        ) as observation:
            import time
            started = time.monotonic()
            ctx.observation = observation
            try:
                result = await tool.handler(args, ctx)
            except RunSuspended as suspension:
                observation.status = suspension.state
                raise
            except Exception as exc:
                observation.fail(exc)
                observation.output = {"error": type(exc).__name__}
                return ToolResult(ok=False, error=str(exc))
            finally:
                observation.extra_metadata["elapsed_ms"] = int((time.monotonic() - started) * 1000)
                ctx.observation = None
            observation.extra_metadata["is_error"] = not result.ok
            if not result.ok and observation.status == "complete":
                observation.status = "failed"
            observation.output = result.value if result.value is not None else {"error": result.error}
            return result


tool_registry = ToolRegistry()
