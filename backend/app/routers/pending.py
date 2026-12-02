from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.services.conversation_service import revise_dispatch_plan
from app.services.pending_stores import (
    pending_bash_commands,
    pending_dispatch_plans,
    pending_questions,
    pending_writes,
)
from app.runner.agent_runner import agent_runner
from app.services.hitl_approval import DecisionRequest, answer_question, deliver_signal, legacy_pending, pending_approvals, pending_signal_owner, pending_signals, resolve_approval

router = APIRouter(prefix="/api/conversations/{conv_id}", tags=["pending"])


@router.get("/pending-writes")
async def list_pending_writes(conv_id: str) -> JSONResponse:
    durable = [legacy_pending(a)[1]["pendingWrite"] for a in pending_approvals(conv_id) if a["toolName"] == "fs_write"]
    return JSONResponse({"pendingWrites": [*pending_writes.list_by_conversation(conv_id), *durable]})


@router.post("/pending-writes/{pw_id}")
async def resolve_pending_write(conv_id: str, pw_id: str, request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    action = body.get("action") if isinstance(body, dict) else None
    if action not in ("approve", "reject"):
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    if any(a["id"] == pw_id and a["toolName"] == "fs_write" for a in pending_approvals(conv_id)):
        try:
            run_id = resolve_approval(conv_id, pw_id, DecisionRequest(action=action))
        except (ValueError, OSError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        agent_runner.resume_signal(run_id)
        return JSONResponse({"ok": True})
    existing = pending_writes.get(pw_id)
    if not existing or existing["conversationId"] != conv_id:
        return JSONResponse({"error": "Pending write not found"}, status_code=404)
    ok = pending_writes.resolve(pw_id, applied=(action == "approve"))
    if not ok:
        return JSONResponse({"error": "Failed to process pending write"}, status_code=500)
    return JSONResponse({"ok": True})


@router.get("/pending-questions")
async def list_pending_questions(conv_id: str) -> JSONResponse:
    return JSONResponse({"pendingQuestions": [*pending_questions.list_by_conversation(conv_id), *pending_signals(conv_id, "ask_user")]})


@router.post("/pending-questions/{qid}")
async def resolve_pending_question(conv_id: str, qid: str, request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    answers = body.get("answers") if isinstance(body, dict) else None
    if not isinstance(answers, dict):
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    if pending_signal_owner(qid, "ask_user") == conv_id:
        try:
            run_id = answer_question(conv_id, qid, answers)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        agent_runner.resume_signal(run_id)
        return JSONResponse({"ok": True})
    existing = pending_questions.get(qid)
    if not existing or existing["conversationId"] != conv_id:
        return JSONResponse({"error": "Pending question not found"}, status_code=404)
    ok = pending_questions.answer(qid, answers)
    if not ok:
        return JSONResponse({"error": "Failed to record answer"}, status_code=500)
    return JSONResponse({"ok": True})


@router.get("/pending-bash-commands")
async def list_pending_bash(conv_id: str) -> JSONResponse:
    durable = [legacy_pending(a)[1]["pendingCommand"] for a in pending_approvals(conv_id) if a["toolName"] == "bash" and a["mandatory"]]
    return JSONResponse({"pendingCommands": [*pending_bash_commands.list_by_conversation(conv_id), *durable]})


@router.post("/pending-bash-commands/{command_id}")
async def resolve_pending_bash(conv_id: str, command_id: str, request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    action = body.get("action") if isinstance(body, dict) else None
    if action not in ("approve", "reject"):
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    if pending_signal_owner(command_id, "tool_approval", "bash") == conv_id:
        try:
            run_id = resolve_approval(conv_id, command_id, DecisionRequest(action=action))
        except (ValueError, OSError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        agent_runner.resume_signal(run_id)
        return JSONResponse({"ok": True})
    existing = pending_bash_commands.get(command_id)
    if not existing or existing["conversationId"] != conv_id:
        return JSONResponse({"error": "Pending command not found"}, status_code=404)
    ok = pending_bash_commands.resolve(command_id, approved=(action == "approve"))
    if not ok:
        return JSONResponse({"error": "Failed to process pending command"}, status_code=500)
    return JSONResponse({"ok": True})


@router.get("/pending-dispatch-plans")
async def list_pending_plans(conv_id: str) -> JSONResponse:
    durable = [legacy_pending(a)[1]["pendingPlan"] for a in pending_approvals(conv_id) if a["toolName"] == "delegate_task"]
    return JSONResponse({"pendingDispatchPlans": [*pending_dispatch_plans.list_by_conversation(conv_id), *durable]})


@router.post("/pending-dispatch-plans/{plan_id}")
async def resolve_pending_plan(conv_id: str, plan_id: str, request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    action = body.get("action") if isinstance(body, dict) else None
    if action not in ("approve", "reject", "revise"):
        return JSONResponse({"error": "Invalid body"}, status_code=400)
    if pending_signal_owner(plan_id, "tool_approval", "delegate_task") == conv_id:
        if action == "revise":
            feedback = str(body.get("feedback") or "").strip()
            if not feedback or len(feedback) > 2000:
                return JSONResponse({"error": "feedback is required and must be at most 2000 characters"}, status_code=400)
            run_id = deliver_signal(conv_id, plan_id, "tool_approval", {"action": "revise", "reason": feedback})
        else:
            try:
                run_id = resolve_approval(conv_id, plan_id, DecisionRequest(action=action))
            except (ValueError, OSError) as exc:
                return JSONResponse({"error": str(exc)}, status_code=422)
        agent_runner.resume_signal(run_id)
        return JSONResponse({"ok": True})
    existing = pending_dispatch_plans.get(plan_id)
    if not existing or existing["conversationId"] != conv_id:
        return JSONResponse({"error": "Pending dispatch plan not found"}, status_code=404)
    if action == "reject":
        ok = pending_dispatch_plans.reject(plan_id)
        return JSONResponse({"ok": True}) if ok else JSONResponse({"error": "Failed to reject"}, status_code=500)
    if action == "revise":
        fb = str(body.get("feedback") or "").strip()
        if not fb:
            return JSONResponse({"error": "feedback is required"}, status_code=400)
        ok, err = revise_dispatch_plan(conversation_id=conv_id, plan_id=plan_id, feedback=fb)
        return JSONResponse({"ok": True}) if ok else JSONResponse({"error": err}, status_code=400)
    ok, err = pending_dispatch_plans.approve(plan_id)
    return JSONResponse({"ok": True}) if ok else JSONResponse({"error": err}, status_code=400)
