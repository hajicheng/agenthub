import asyncio
from contextlib import suppress
from types import SimpleNamespace
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.adapters.external.rpc import RpcError
from app.adapters.external.drivers import claude_binary, codex_policy
from app.adapters.external.acp import ACP_KINDS, AcpSessionRuntime
from app.services.agent_service import get_agent
from app.services.external_sessions import external_sessions
from app.services.fs_service import get_workspace_for_conversation
from app.services.workspace_utils import get_effective_cwd

router = APIRouter(prefix="/api/conversations/{conversation_id}/agents/{agent_id}/session")


class ControlRequest(BaseModel):
    targetTurnId: str | None = None


async def rollback(client, thread, target):
    cursor = None
    seen = set()
    newer = []
    while cursor not in seen:
        seen.add(cursor)
        try:
            page = await client.call("thread/turns/list", {"threadId": thread, "cursor": cursor,
                                     "limit": 100, "sortDirection": "desc", "itemsView": "summary"})
        except RpcError:
            history = await client.call("thread/read", {"threadId": thread, "includeTurns": True})
            ids = [turn["id"] for turn in history["thread"]["turns"]]
            if target not in ids:
                raise ValueError("Target turn is outside this thread")
            count = len(ids) - ids.index(target) - 1
            if count:
                await client.call("thread/rollback", {"threadId": thread, "numTurns": count})
            return
        for turn in page["data"]:
            if turn["id"] == target:
                if newer:
                    await client.call("thread/revert", {"threadId": thread, "beforeTurnId": newer[-1]})
                return
            newer.append(turn["id"])
        cursor = page.get("nextCursor")
        if not cursor:
            break
    raise ValueError("Target turn is outside this thread")


@router.post("/{action}")
async def control(conversation_id: str, agent_id: str, action: Literal["compact", "rollback", "fork"],
                  body: ControlRequest | None = None):
    from app.db.client import db_read
    from app.tools.command_scope import command_scopes
    from uuid import uuid4

    agent, ws = get_agent(agent_id), get_workspace_for_conversation(conversation_id)
    if not agent or not ws:
        raise HTTPException(404, "Session not found")
    with db_read() as db:
        approval_mode = db.execute("SELECT approval_mode FROM conversations WHERE id=?", (conversation_id,)).fetchone()[0]
        if not db.execute("""SELECT 1 FROM provider_sessions WHERE conversation_id=? AND agent_id=? AND session_scope_key='conversation' AND status='active'""",
                          (conversation_id, agent_id)).fetchone():
            raise HTTPException(404, "Session not found")
    inp = SimpleNamespace(conversation_id=conversation_id, agent_id=agent_id, run_id="control_" + uuid4().hex,
                          workspace_path=get_effective_cwd(ws), model_id=agent.get("modelId"),
                          provider_options=agent.get("providerOptions", {}), session_scope_key="conversation",
                          prompt="", attachments=[], history=[])
    target = body.targetTurnId if body else None
    try:
        async with external_sessions.lease(agent, inp, asyncio.Event()) as session:
            thread, client = session.native_thread, session.client
            if not thread:
                raise HTTPException(409, "Native thread no longer matches the current configuration")
            if session.instance.driverKind == "codex":
                await client.call("thread/resume", {"threadId": thread, "cwd": inp.workspace_path,
                                                    **codex_policy(approval_mode, ws["mode"])})
                if action == "compact":
                    await client.call("thread/compact/start", {"threadId": thread})
                elif action == "fork":
                    thread = (await client.call("thread/fork", {"threadId": thread}))["thread"]["id"]
                    if target:
                        await rollback(client, thread, target)
                elif target:
                    await rollback(client, thread, target)
                else:
                    raise HTTPException(422, "targetTurnId is required")
            elif session.instance.driverKind == "opencode":
                if action == "fork":
                    thread = await client.fork_session(thread, target)
                elif action == "compact":
                    await client.summarize_session(thread)
                else:
                    raise HTTPException(422, "OpenCode does not support rollback")
            elif session.instance.driverKind == "pi":
                if action == "compact":
                    await client.command("switch_session", {"sessionPath": thread})
                    await client.command("compact", timeout=120)
                else:
                    raise HTTPException(422, f"Pi does not support {action}")
            elif session.instance.driverKind == "cursor":
                if action == "rollback":
                    if not target:
                        raise HTTPException(422, "targetTurnId is required")
                    await client.call("thread.rollback", {
                        "threadId": thread, "targetTurnId": target, "cwd": inp.workspace_path,
                        "binaryPath": session.instance.config.binaryPath,
                        "launchArgs": session.instance.config.launchArgs,
                    })
                else:
                    raise HTTPException(422, f"Cursor does not support {action}")
            elif session.instance.driverKind == "muse":
                if action == "compact":
                    await client.call("thread.compact", {
                        "threadId": thread, "cwd": inp.workspace_path,
                        "binaryPath": session.instance.config.binaryPath,
                        "launchArgs": session.instance.config.launchArgs,
                        "sandbox": ws["mode"] == "sandbox",
                        "approvalMode": approval_mode,
                    }, timeout=120)
                else:
                    raise HTTPException(422, f"Muse does not support {action}")
            elif session.instance.driverKind in ACP_KINDS:
                runtime = AcpSessionRuntime(client, session.instance, inp.workspace_path)
                if action == "compact":
                    loaded, resumed, _ = await runtime.open(thread)
                    if not resumed or loaded != thread:
                        raise ValueError("ACP session is no longer available")
                thread = await runtime.control(action, thread, target)
            elif action == "fork":
                result = await client.call("thread.fork", {"threadId": thread, "targetTurnId": target, "cwd": inp.workspace_path})
                thread = result["sessionId"]
            elif action == "compact":
                await client.call("thread.compact", {"threadId": thread, "cwd": inp.workspace_path,
                                  "binaryPath": claude_binary(session.instance.config.binaryPath)}, timeout=120)
            else:
                raise HTTPException(422, "Claude CLI does not support rollback")
            if action == "fork":
                external_sessions.bind(inp, session, thread)
            return {"nativeThreadId": thread}
    except (ValueError, RpcError) as exc:
        raise HTTPException(409, str(exc)) from exc
    finally:
        command_scopes.release(inp.run_id)
