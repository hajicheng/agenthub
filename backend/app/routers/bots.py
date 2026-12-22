"""REST endpoints for standalone Bot identity, multi-chat, managed files, and memory grants."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.services import bot_files, bot_service
from app.workflow import repository as workflows

router = APIRouter(prefix="/api/bots", tags=["bots"])


class CreateBotBody(BaseModel, extra="forbid"):
    name: str = Field(min_length=1, max_length=100)
    avatar: str = Field(default="penguin", max_length=49152)
    purpose: str = Field(default="", max_length=4000)
    agentId: str | None = Field(default=None, min_length=1, max_length=128)
    workflowId: str | None = Field(default=None, min_length=1, max_length=128)
    workflowRevision: int | None = Field(default=None, ge=0, strict=True)
    modelId: str | None = Field(default=None, min_length=1, max_length=200)
    reasoningEffort: str | None = Field(default=None, min_length=1, max_length=64)
    approvalMode: Literal["ask", "auto", "full"] = "ask"
    boundPath: str | None = None


class UpdateBotBody(BaseModel, extra="forbid"):
    agentId: str | None = Field(default=None, min_length=1, max_length=128)
    expectedRevision: int = Field(ge=1, strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    avatar: str | None = Field(default=None, max_length=49152)
    modelId: str | None = Field(default=None, max_length=200)
    reasoningEffort: str | None = Field(default=None, max_length=64)
    memoryEnabled: bool | None = None
    state: Literal["active", "archived"] | None = None


class CreateBotChatBody(BaseModel, extra="forbid"):
    title: str | None = Field(default=None, max_length=100)
    boundPath: str | None = None
    approvalMode: Literal["ask", "auto", "full"] = "ask"


class UpdateBotFileBody(BaseModel, extra="forbid"):
    expectedRevision: int = Field(ge=1, strict=True)
    content: str


class UpdateMemoryGrantBody(BaseModel, extra="forbid"):
    scopeKind: Literal["group_chat", "workflow_node"]
    scopeId: str = Field(min_length=1, max_length=128)
    nodeId: str = Field(default="", max_length=128)
    allowed: bool = Field(strict=True)


class UpdateGroupSettingsBody(BaseModel, extra="forbid"):
    defaultBotId: str | None = None


@router.get("")
async def get_bots() -> JSONResponse:
    return JSONResponse({"bots": bot_service.list_bots(include_archived=True)})


@router.post("")
async def post_bot(body: CreateBotBody) -> JSONResponse:
    try:
        res = bot_service.create_bot(
            name=body.name,
            avatar=body.avatar,
            purpose=body.purpose,
            agent_id=body.agentId,
            workflow_id=body.workflowId,
            workflow_revision=body.workflowRevision,
            model_id=body.modelId,
            reasoning_effort=body.reasoningEffort,
            approval_mode=body.approvalMode,
            bound_path=body.boundPath,
        )
        return JSONResponse(res, status_code=201)
    except workflows.Conflict as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except (bot_files.BotFileFormatError, bot_files.BotFileSecurityError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@router.get("/memory-grants")
async def get_scope_memory_grants(scopeKind: Literal["group_chat", "workflow_node"], scopeId: str, nodeId: str = "") -> JSONResponse:
    return JSONResponse({"grants": bot_service.list_scope_memory_grants(scopeKind, scopeId, nodeId)})


@router.get("/{bot_id}")
async def get_bot_detail(bot_id: str) -> JSONResponse:
    try:
        return JSONResponse({"bot": bot_service.get_bot(bot_id)})
    except LookupError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)


@router.patch("/{bot_id}")
async def patch_bot(bot_id: str, body: UpdateBotBody) -> JSONResponse:
    fields = body.model_fields_set
    try:
        bot = bot_service.update_bot(
            bot_id,
            expected_revision=body.expectedRevision,
            agent_id=body.agentId,
            name=body.name if "name" in fields else None,
            avatar=body.avatar if "avatar" in fields else None,
            model_id=body.modelId if "modelId" in fields else bot_service._UNSET,
            reasoning_effort=body.reasoningEffort if "reasoningEffort" in fields else bot_service._UNSET,
            memory_enabled=body.memoryEnabled if "memoryEnabled" in fields else None,
            state=body.state if "state" in fields else None,
        )
        return JSONResponse({"bot": bot})
    except LookupError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except bot_files.BotRevisionConflictError as exc:
        return JSONResponse(
            {"error": str(exc), "currentRevision": exc.current_revision},
            status_code=409,
        )
    except (bot_files.BotFileFormatError, bot_files.BotFileSecurityError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@router.post("/{bot_id}/chats")
async def post_bot_chat(bot_id: str, body: CreateBotChatBody) -> JSONResponse:
    try:
        conv = bot_service.create_bot_chat(
            bot_id,
            title=body.title,
            bound_path=body.boundPath,
            approval_mode=body.approvalMode,
        )
        return JSONResponse({"conversation": conv}, status_code=201)
    except LookupError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


async def _get_fixed_file(bot_id: str, kind: bot_files.FileKind) -> JSONResponse:
    try:
        return JSONResponse(bot_service.get_bot_file(bot_id, kind))
    except LookupError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except (bot_files.BotFileSecurityError, bot_files.BotFileFormatError, FileNotFoundError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    except bot_files.BotFileRecoveryConflictError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)


async def _put_fixed_file(bot_id: str, kind: bot_files.FileKind, body: UpdateBotFileBody) -> JSONResponse:
    try:
        return JSONResponse(bot_service.update_bot_file(bot_id, kind, body.content, body.expectedRevision))
    except LookupError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except bot_files.BotRevisionConflictError as exc:
        return JSONResponse(
            {
                "error": str(exc),
                "currentRevision": exc.current_revision,
                "currentContent": exc.current_content,
            },
            status_code=409,
        )
    except (bot_files.BotFileSecurityError, bot_files.BotFileFormatError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    except bot_files.BotFileRecoveryConflictError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)


@router.get("/{bot_id}/soul")
async def get_bot_soul(bot_id: str) -> JSONResponse:
    return await _get_fixed_file(bot_id, "soul")


@router.put("/{bot_id}/soul")
async def put_bot_soul(bot_id: str, body: UpdateBotFileBody) -> JSONResponse:
    return await _put_fixed_file(bot_id, "soul", body)


@router.get("/{bot_id}/memory")
async def get_bot_memory(bot_id: str) -> JSONResponse:
    return await _get_fixed_file(bot_id, "memory")


@router.put("/{bot_id}/memory")
async def put_bot_memory(bot_id: str, body: UpdateBotFileBody) -> JSONResponse:
    return await _put_fixed_file(bot_id, "memory", body)


@router.put("/{bot_id}/memory-grants")
async def put_bot_memory_grant(bot_id: str, body: UpdateMemoryGrantBody) -> JSONResponse:
    try:
        res = bot_service.set_bot_memory_grant(
            bot_id,
            scope_kind=body.scopeKind,
            scope_id=body.scopeId,
            node_id=body.nodeId,
            allowed=body.allowed,
        )
        return JSONResponse(res)
    except LookupError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except PermissionError as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@router.patch("/groups/{group_id}")
async def patch_bot_group(group_id: str, body: UpdateGroupSettingsBody) -> JSONResponse:
    try:
        conv = bot_service.update_bot_group_settings(group_id, default_bot_id=body.defaultBotId)
        return JSONResponse({"conversation": conv})
    except LookupError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
