from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.runner.agent_runner import agent_runner
from app.runner.run_queue import list_queue, patch_queue
from app.services.hitl_approval import DecisionRequest, list_grants, pending_approvals, resolve_approval, revoke_grant

router = APIRouter(prefix="/api/conversations/{conv_id}", tags=["runtime"])


class QueueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["interrupt", "steer", "follow_up"]
    content: str = Field(max_length=100_000)
    attachmentIds: list[str] = Field(default_factory=list, max_length=50)
    requestId: str | None = Field(default=None, min_length=1, max_length=200)


class QueuePatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    content: str | None = Field(default=None, min_length=1, max_length=100_000)
    action: Literal["cancel", "return", "up", "down"] | None = None
    beforeId: str | None = None


@router.get("/runs")
async def list_runs(conv_id: str) -> dict:
    return runtime_snapshot(conv_id)


def runtime_snapshot(conv_id: str) -> dict:
    from app.services.background_task_service import background_task_service
    from app.tools.command_scope import command_scopes
    outputs = {command.call_id: {"conversationId": conv_id, "runId": command.ctx.run_id,
                                "messageId": command.ctx.message_id, **command.tails,
                                "elapsedMs": command.elapsed_ms, "truncated": command.tail_truncated}
               for scope in command_scopes.scopes.values() for command in scope.processes.values()
               if command.ctx.conversation_id == conv_id and command.ctx.message_id and not command.background_task_id}
    return {"runs": agent_runner.run_snapshot(conv_id), "items": list_queue(conv_id), "approvals": pending_approvals(conv_id),
            "backgroundTasks": background_task_service.list(conv_id), "toolOutputs": outputs}


@router.get("/runs/{run_id}/queue")
async def get_queue(conv_id: str, run_id: str) -> dict:
    return {"items": list_queue(conv_id, run_id)}


@router.post("/runs/{run_id}/queue", status_code=202)
async def post_queue(conv_id: str, run_id: str, body: QueueRequest) -> dict:
    if not body.content.strip() and not body.attachmentIds:
        raise HTTPException(422, "Queue requires content or attachments")
    if len(set(body.attachmentIds)) != len(body.attachmentIds):
        raise HTTPException(422, "Duplicate attachments")
    try:
        return agent_runner.submit_input(conv_id, run_id, body.mode, body.content, body.attachmentIds, body.requestId)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.patch("/runs/{run_id}/queue/{item_id}")
async def edit_queue(conv_id: str, run_id: str, item_id: str, body: QueuePatch) -> dict:
    if body.content is not None and not body.content.strip():
        raise HTTPException(422, "Queue content cannot be blank")
    try:
        patch_queue(conv_id, run_id, item_id, content=body.content, action=body.action, before_id=body.beforeId)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"items": list_queue(conv_id)}


@router.post("/runs/{run_id}/resume")
async def resume_run(conv_id: str, run_id: str) -> dict:
    try:
        resumed = agent_runner.resume(conv_id, run_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not resumed:
        raise HTTPException(409, "Run or queue cannot be resumed")
    return {"ok": True}


@router.get("/pending-approvals")
async def get_approvals(conv_id: str) -> dict:
    return {"approvals": pending_approvals(conv_id)}


@router.post("/pending-approvals/{approval_id}")
async def post_approval(conv_id: str, approval_id: str, body: DecisionRequest) -> dict:
    try:
        run_id = resolve_approval(conv_id, approval_id, body)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc
    agent_runner.resume_signal(run_id)
    return {"ok": True}


@router.get("/approval-grants")
async def get_grants(conv_id: str) -> dict:
    return {"grants": list_grants(conv_id)}


@router.delete("/approval-grants/{grant_id}")
async def delete_grant(conv_id: str, grant_id: str) -> dict:
    try:
        revoke_grant(conv_id, grant_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True}
