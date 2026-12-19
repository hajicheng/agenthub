from __future__ import annotations

from contextlib import suppress
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.db.client import db_tx
from app.config import get_workspaces_root
from app.workflow import repository as workflows

from app.services.context_compaction_service import compact_conversation
from app.services.conversation_service import (
    add_agents_to_conversation,
    clear_conversation_history,
    create_conversation,
    delete_conversation,
    list_conversations,
    list_messages_snapshot,
    regenerate_latest_response,
    rename_conversation,
    send_message,
    set_conversation_approval_mode,
    set_conversation_run_token_budget,
    set_conversation_runtime_overrides,
    toggle_archive_conversation,
    toggle_pin_conversation,
    workflow_conversation_roster,
)
from app.services.deploy_command_service import (
    deploy_selected_artifact,
    handle_deploy_command,
    list_deploy_candidates,
)
from app.routers.runtime import runtime_snapshot

router = APIRouter(prefix="/api/conversations", tags=["conversations"])


@router.get("")
async def get_conversations() -> JSONResponse:
    return JSONResponse({"conversations": list_conversations()})


class NewConversation(BaseModel):
    mode: Literal["single", "group"] | None = None
    agentIds: list[str] = Field(default_factory=list)
    title: str | None = None
    boundPath: str | None = None
    workflowId: str | None = Field(default=None, min_length=1, max_length=128)


@router.post("")
async def post_conversation(request: Request) -> JSONResponse:
    try:
        body = NewConversation.model_validate(await request.json())
    except ValueError:
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    if body.workflowId is None and body.mode is None:
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    conv = None
    try:
        with db_tx() as db:
            agent_ids, mode = body.agentIds, body.mode
            if body.workflowId is not None:
                db.execute("BEGIN IMMEDIATE")
                workflow = workflows.get_workflow(body.workflowId, transaction=db)
                referenced = workflows.collect_agents(workflow, transaction=db)
                mode, agent_ids = workflow_conversation_roster(db, [*agent_ids, *referenced])
            conv = create_conversation(mode=mode, agent_ids=agent_ids, title=body.title,
                                       bound_path=body.boundPath, workflow_id=body.workflowId, transaction=db)
    except Exception as exc:
        if conv is not None:
            with suppress(OSError):
                (get_workspaces_root() / conv["id"]).rmdir()
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"conversation": conv}, status_code=201)


@router.delete("/{conv_id}")
async def remove_conversation(conv_id: str) -> JSONResponse:
    try:
        await delete_conversation(conv_id)
        return JSONResponse({"ok": True})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)


@router.patch("/{conv_id}")
async def patch_conversation(conv_id: str, request: Request) -> JSONResponse:
    try:
        body: dict[str, Any] = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    if not isinstance(body, dict) or not any(
        k in body for k in ("addAgentIds", "title", "approvalMode", "fsWriteApprovalMode", "runTokenBudget", "runtimeOverrides", "togglePin", "toggleArchive")
    ):
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    try:
        conv = None
        if body.get("title") is not None:
            conv = rename_conversation(conv_id, str(body["title"]))
        if body.get("addAgentIds") is not None:
            conv = add_agents_to_conversation(conv_id, list(body["addAgentIds"]))
        if body.get("approvalMode") is not None:
            conv = set_conversation_approval_mode(conv_id, str(body["approvalMode"]))
        elif body.get("fsWriteApprovalMode") is not None:
            mapped = {"review": "ask", "auto": "full"}.get(str(body["fsWriteApprovalMode"]))
            if not mapped:
                raise ValueError("Invalid legacy approval mode")
            conv = set_conversation_approval_mode(conv_id, mapped)
        if "runTokenBudget" in body:
            conv = set_conversation_run_token_budget(conv_id, body["runTokenBudget"])
        if "runtimeOverrides" in body:
            conv = set_conversation_runtime_overrides(conv_id, body["runtimeOverrides"])
        if body.get("togglePin") is True:
            conv = toggle_pin_conversation(conv_id)
        if body.get("toggleArchive") is True:
            conv = toggle_archive_conversation(conv_id)
        return JSONResponse({"conversation": conv})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@router.get("/{conv_id}/messages")
async def get_messages(conv_id: str) -> JSONResponse:
    return JSONResponse({**list_messages_snapshot(conv_id), "runtime": runtime_snapshot(conv_id)})


@router.post("/{conv_id}/messages")
async def post_message(conv_id: str, request: Request) -> JSONResponse:
    try:
        body: dict[str, Any] = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    content = str(body.get("content") or "")
    mentioned_ids = body.get("mentionedAgentIds", [])
    if not isinstance(mentioned_ids, list) or not all(isinstance(i, str) for i in mentioned_ids):
        return JSONResponse({"error": "Invalid mentionedAgentIds"}, status_code=400)
    dispatch_mode = body.get("dispatchMode")
    if dispatch_mode not in (None, "workflow", "chat"):
        return JSONResponse({"error": "Invalid dispatchMode"}, status_code=400)
    att_ids = body.get("attachmentIds")
    if att_ids is not None and (not isinstance(att_ids, list) or not all(isinstance(i, str) for i in att_ids)):
        return JSONResponse({"error": "Invalid attachmentIds"}, status_code=400)
    if not content.strip() and not att_ids:
        return JSONResponse({"error": "必须提供 content 或 attachmentIds 之一"}, status_code=400)
    try:
        res = await send_message(
            conversation_id=conv_id,
            content=content,
            parent_message_id=body.get("parentMessageId"),
            attachment_ids=att_ids,
            dispatch_mode=dispatch_mode,
            mentioned_agent_ids=mentioned_ids,
        )
        return JSONResponse(res, status_code=202)
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@router.delete("/{conv_id}/messages")
async def delete_messages(conv_id: str) -> JSONResponse:
    try:
        return JSONResponse(clear_conversation_history(conv_id))
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except ValueError as exc:
        status = 404 if str(exc).startswith("Conversation not found") else 400
        return JSONResponse({"error": str(exc)}, status_code=status)


@router.post("/{conv_id}/regenerate")
async def post_regenerate(conv_id: str) -> JSONResponse:
    try:
        return JSONResponse(await regenerate_latest_response(conv_id))
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@router.post("/{conv_id}/compact")
async def post_compact(conv_id: str) -> JSONResponse:
    try:
        return JSONResponse(await compact_conversation(conv_id))
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@router.get("/{conv_id}/deploy")
async def get_deploy_candidates(conv_id: str) -> JSONResponse:
    try:
        return JSONResponse({"candidates": list_deploy_candidates(conv_id)})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@router.post("/{conv_id}/deploy")
async def post_deploy(conv_id: str, request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        body = {}
    artifact_id = body.get("artifactId") if isinstance(body, dict) else None
    try:
        res = (
            deploy_selected_artifact(conversation_id=conv_id, artifact_id=str(artifact_id))
            if artifact_id
            else handle_deploy_command(conversation_id=conv_id)
        )
        return JSONResponse(res)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
