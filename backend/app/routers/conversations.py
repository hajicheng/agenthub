from __future__ import annotations

import base64
from contextlib import suppress
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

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
    switch_bot_chat_agent,
    switch_workspace,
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


class BotProfile(BaseModel, extra="forbid"):
    purpose: str = Field(default="", max_length=4000)
    avatar: str = Field(default="penguin", max_length=49152)

    @field_validator("avatar")
    @classmethod
    def validate_avatar(cls, value: str) -> str:
        if value in ("penguin", "owl", "fox", "cat", "bear", "rabbit"):
            return value
        prefix = "data:image/jpeg;base64,"
        if value.startswith(prefix):
            image = base64.b64decode(value[len(prefix):], validate=True)
            if image.startswith(b"\xff\xd8\xff") and image.endswith(b"\xff\xd9"):
                return value
        raise ValueError("Invalid Bot avatar")


class BotLaunch(BaseModel, extra="forbid"):
    modelId: str | None = Field(default=None, min_length=1, max_length=200)
    reasoningEffort: str | None = Field(default=None, min_length=1, max_length=64)
    approvalMode: Literal["ask", "auto", "full"] = "ask"


class NewConversation(BaseModel):
    mode: Literal["single", "group"] | None = None
    agentIds: list[str] = Field(default_factory=list)
    title: str | None = None
    boundPath: str | None = None
    workflowId: str | None = Field(default=None, min_length=1, max_length=128)
    isBot: bool = Field(default=False, strict=True)
    botProfile: BotProfile | None = None
    botLaunch: BotLaunch | None = None
    workflowRevision: int | None = Field(default=None, ge=0, strict=True)


class NewBotGroup(BaseModel, extra="forbid"):
    title: str = Field(min_length=1, max_length=100)
    botIds: list[str] = Field(min_length=2)
    defaultBotId: str | None = None


@router.post("/bot-groups")
async def create_bot_group(body: NewBotGroup) -> JSONResponse:
    from app.services.bot_groups import make_group
    from app.services.bot_service import enrich_conversation_dict

    try:
        if not body.title.strip():
            raise ValueError("请填写群聊名称")
        with db_tx() as db:
            db.execute("BEGIN IMMEDIATE")
            group = make_group(db, body.botIds, body.defaultBotId)
            ids = list(dict.fromkeys(m["agentId"] for m in group["members"] if m.get("agentId"))) or ["ag_orchestrator"]
            conv = create_conversation(mode="group", agent_ids=ids, title=body.title.strip(),
                                       is_bot=True, bot_group=group, transaction=db)
            for pos, member in enumerate(group["members"]):
                db.execute(
                    "INSERT INTO bot_group_members(group_conversation_id, bot_id, position) VALUES(?, ?, ?)",
                    (conv["id"], member["id"], pos),
                )
            conv = enrich_conversation_dict(db, conv)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"conversation": conv}, status_code=201)


@router.post("")
async def post_conversation(request: Request) -> JSONResponse:
    try:
        body = NewConversation.model_validate(await request.json())
    except ValueError:
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    if body.workflowId is None and body.mode is None:
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    if not body.isBot and (body.botProfile or body.botLaunch):
        return JSONResponse({"error": "Bot settings require a Bot conversation"}, status_code=400)
    launch = body.botLaunch or BotLaunch()
    if body.isBot:
        from app.services import bot_files, bot_service

        body.title = (body.title or "").strip()
        if not 1 <= len(body.title) <= 100:
            return JSONResponse({"error": "Bot 名称需为 1 至 100 个字符"}, status_code=400)
        if body.workflowId:
            if launch.modelId or launch.reasoningEffort:
                return JSONResponse({"error": "请在编排节点设置模型与推理强度"}, status_code=400)
            if body.mode or body.agentIds or body.workflowRevision is None:
                return JSONResponse({"error": "请仅选择一个已保存的编排版本"}, status_code=400)
        elif body.mode != "single" or len(body.agentIds) != 1 or body.workflowRevision is not None:
            return JSONResponse({"error": "请选择一位 Agent"}, status_code=400)
        try:
            res = bot_service.create_bot(
                name=body.title,
                avatar=body.botProfile.avatar if body.botProfile else "penguin",
                purpose=body.botProfile.purpose if body.botProfile else "",
                agent_id=body.agentIds[0] if not body.workflowId else None,
                workflow_id=body.workflowId,
                workflow_revision=body.workflowRevision,
                model_id=launch.modelId,
                reasoning_effort=launch.reasoningEffort,
                approval_mode=launch.approvalMode,
                bound_path=body.boundPath,
                legacy_use_conv_id=True,
            )
            return JSONResponse({"conversation": res["conversation"], "bot": res["bot"]}, status_code=201)
        except workflows.Conflict as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        except (bot_files.BotFileFormatError, bot_files.BotFileSecurityError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
    conv = None
    try:
        with db_tx() as db:
            agent_ids, mode = body.agentIds, body.mode
            workflow_id = body.workflowId
            if workflow_id is not None:
                db.execute("BEGIN IMMEDIATE")
                workflow = workflows.get_workflow(workflow_id, transaction=db)
                referenced = workflows.collect_agents(workflow, transaction=db)
                mode, agent_ids = workflow_conversation_roster(db, [*agent_ids, *referenced])
            conv = create_conversation(mode=mode, agent_ids=agent_ids, title=body.title,
                                       bound_path=body.boundPath, workflow_id=workflow_id, transaction=db,
                                       is_bot=False)
    except workflows.Conflict as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except Exception as exc:
        if conv is not None:
            with suppress(OSError, ValueError):
                (get_workspaces_root(conv["workspaceMode"]) / conv["id"]).rmdir()
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"conversation": conv}, status_code=201)


@router.delete("/{conv_id}")
async def remove_conversation(conv_id: str) -> JSONResponse:
    try:
        await delete_conversation(conv_id)
        return JSONResponse({"ok": True})
    except PermissionError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)


class WorkspaceChange(BaseModel):
    boundPath: str | None
    confirmed: bool = Field(default=False, strict=True)


@router.patch("/{conv_id}/workspace")
async def patch_workspace(conv_id: str, body: WorkspaceChange) -> JSONResponse:
    try:
        conv = await switch_workspace(conv_id, body.boundPath, body.confirmed)
        return JSONResponse({"conversation": conv})
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except (ValueError, OSError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


class SwitchBotChatAgentBody(BaseModel, extra="forbid"):
    agentId: str = Field(min_length=1, max_length=128)


@router.patch("/{conv_id}/bot-agent")
async def patch_bot_chat_agent(conv_id: str, body: SwitchBotChatAgentBody) -> JSONResponse:
    try:
        return JSONResponse({"conversation": switch_bot_chat_agent(conv_id, body.agentId)})
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)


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
