from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.db.client import db_read
from app.services.background_task_service import background_task_service
from app.tools.command_scope import read_log

router = APIRouter(prefix="/api/conversations/{conv_id}", tags=["background-tasks"])


@router.get("/tool-logs/{call_id}")
async def tool_log(conv_id: str, call_id: str) -> dict:
    with db_read() as conn:
        owner = conn.execute(
            """SELECT 1 FROM messages m, json_each(m.parts) p
               WHERE m.conversation_id = ? AND json_extract(p.value, '$.type') = 'tool_use'
               AND json_extract(p.value, '$.callId') = ? UNION ALL
               SELECT 1 FROM run_steps s JOIN agent_runs r ON r.id = s.run_id
               WHERE r.conversation_id = ? AND s.tool_call_id = ? LIMIT 1""", (conv_id, call_id, conv_id, call_id),
        ).fetchone()
    if not owner:
        raise HTTPException(404, "Tool log not found in this conversation")
    try:
        return read_log(call_id)
    except (LookupError, ValueError) as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/runs/{run_id}/tools/{call_id}/background", status_code=202)
async def handoff(conv_id: str, run_id: str, call_id: str) -> dict:
    try:
        return {"task": background_task_service.handoff(conv_id, run_id, call_id)}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/background-tasks")
async def list_tasks(conv_id: str) -> dict:
    return {"tasks": background_task_service.list(conv_id)}


@router.get("/background-tasks/{task_id}/log")
async def task_log(conv_id: str, task_id: str) -> dict:
    try:
        return background_task_service.log(conv_id, task_id)
    except (LookupError, ValueError) as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/background-tasks/{task_id}/cancel")
async def cancel(conv_id: str, task_id: str) -> dict:
    try:
        return {"task": await background_task_service.cancel(conv_id, task_id)}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
