from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from typing import Any

from app.adapters.types import AdapterInput
from app.ids import new_message_id, new_tool_call_id
from app.runner.guardrails import GuardrailsConfig, sanitize_messages_for_provider
from app.runner.run_queue import now_ms
from app.services.artifact_service import get_artifact
from app.adapters.multimodal import build_openai_user_content, load_attachments
from app.services.hitl_approval import authorize_tool
from app.tools.registry import tool_registry
from app.tools.types import ToolContext, ToolResult


class BotAccessRevokedError(RuntimeError):
    """Raised before a follow-up model call when Bot memory or grant authorization was revoked mid-run."""


def assert_bot_access(inp: AdapterInput) -> None:
    """Re-verify Bot memory hash and grant authorization immediately before sending a provider request."""
    if inp.verify_bot_access is not None:
        allowed, reason = inp.verify_bot_access()
        if not allowed:
            raise BotAccessRevokedError(reason or "Bot 长期记忆或授权已变更，请重新发起运行")


@dataclass
class ModelTurn:
    text: str = ""
    reasoning: str = ""
    calls: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=lambda: dict.fromkeys(
        ("inputTokens", "outputTokens", "cacheCreationTokens", "cacheReadTokens"), 0,
    ))


def tool_message(call_id: str, result: ToolResult) -> dict:
    return {
        "role": "tool", "tool_call_id": call_id, "isError": not result.ok,
        "content": json.dumps(result.value if result.value is not None else {"error": result.error}, ensure_ascii=False),
    }


def render_user_parts(parts: list[dict], *, conversation_id: str, vision: bool) -> str | list[dict]:
    text = "\n".join(part["content"] for part in parts if part["type"] == "text")
    attachments = [part for part in parts if part["type"] in ("image_attachment", "file_attachment")]
    if attachments:
        text += "\n\nAttachments (read_attachment): " + ", ".join(
            f"{part['fileName']} ({part['attachmentId']})" for part in attachments
        )
    items = load_attachments(conversation_id, [part["attachmentId"] for part in attachments])
    return build_openai_user_content(text, items, supports_vision=vision)


async def run_model_loop(
    inp: AdapterInput,
    abort_event: asyncio.Event,
    model_id: str,
    initial_content: Any,
    tools: list[str],
    generate: Callable[[list[dict], bool, ModelTurn], AsyncIterator[tuple[str, str]]],
) -> AsyncIterator[dict]:
    runtime = inp.runtime
    checkpoint = runtime.checkpoint if runtime else {}
    max_turns = runtime.config.maxTurns if runtime else GuardrailsConfig().maxTurns
    usage = checkpoint.get("usage") or {
        "inputTokens": 0, "outputTokens": 0, "cacheCreationTokens": 0,
        "cacheReadTokens": 0, "lastInputTokens": 0, "model": model_id,
    }
    history = checkpoint.get("bargeHistory", inp.history)
    messages = checkpoint.get("messages") or [*history, {"role": "user", "content": initial_content}]
    if runtime and not checkpoint.get("messages"):
        checkpoint["historyLength"] = len(history) + 1
    batch = checkpoint.get("batch")
    turn = checkpoint.get("turn", 0)
    def ev(kind: str, **fields) -> dict:
        return {"type": kind, "conversationId": inp.conversation_id, "timestamp": now_ms(), **fields}

    if not batch and checkpoint.get("lastModelMessage"):
        yield ev("message.end", messageId=checkpoint["lastModelMessage"])
    if checkpoint.get("terminal"):
        return

    ctx = ToolContext(inp.conversation_id, inp.workspace_path, inp.agent_id, inp.run_id, abort_event, inp.delegate_task)
    while batch or turn < max_turns:
        if abort_event.is_set():
            return
        if not batch:
            mid = new_message_id()
            if runtime:
                runtime.begin_model(
                    turn, messages, usage, mid,
                    lambda parts: render_user_parts(parts, conversation_id=inp.conversation_id, vision=inp.supports_vision),
                )
            notice, budget_warning = runtime.model_notice() if runtime else (None, False)
            capped = bool(runtime and runtime.stop_reason)
            can_use_tools = bool(tools) and turn < max_turns - 1 and not capped
            outgoing = sanitize_messages_for_provider(messages, runtime.dangling_repaired if runtime else None)
            if turn == max_turns - 1 and not notice:
                notice = "This is the final turn. Give a final summary and call no tools."
            if notice:
                outgoing.append({"role": "user", "content": notice})
            assert_bot_access(inp)
            yield ev("message.start", messageId=mid, agentId=inp.agent_id, runId=inp.run_id)
            model = ModelTurn()
            part_indices: dict[str, int] = {}
            async with aclosing(generate(outgoing, can_use_tools, model)) as stream:
                async for kind, text in stream:
                    if abort_event.is_set():
                        return
                    if kind not in part_indices:
                        part_indices[kind] = len(part_indices)
                        yield ev("part.start", messageId=mid, partIndex=part_indices[kind], part={"type": kind, "content": ""})
                    yield ev("part.delta", messageId=mid, partIndex=part_indices[kind], delta={"type": f"{kind}.append", "text": text})
            if abort_event.is_set():
                return
            for part_index in part_indices.values():
                yield ev("part.end", messageId=mid, partIndex=part_index)
            for key, count in model.usage.items():
                usage[key] += count
            usage["lastInputTokens"] = model.usage["inputTokens"]
            assistant = {"role": "assistant", "content": model.text or None}
            if model.reasoning:
                assistant["reasoning_content"] = model.reasoning
            calls = []
            for call in model.calls if can_use_tools else []:
                if not call["name"]:
                    continue
                # Provider IDs may repeat across conversations; logs require globally unique ownership.
                call_id = new_tool_call_id()
                calls.append({**call, "id": call_id})
            if calls:
                assistant["tool_calls"] = [
                    {"id": call["id"], "type": "function",
                     "function": {"name": call["name"], "arguments": json.dumps(
                         call["args"] if isinstance(call["args"], dict) else {}, ensure_ascii=False,
                     )}}
                    for call in calls
                ]
            messages.append(assistant)
            batch = {"turn": turn, "messageId": mid, "calls": calls} if calls else None
            terminal = not batch and (capped or turn + 1 == max_turns)
            if runtime:
                terminal = runtime.model_done(turn, messages, usage, model.usage, batch, mid,
                                              terminal=terminal, saw_budget_warning=budget_warning)
            if any(model.usage.values()):
                yield ev("message.usage", messageId=mid, usage=model.usage)
            turn += 1
            if not batch:
                yield ev("message.end", messageId=mid)
                if not terminal and runtime and runtime.has_steer():
                    continue
                break

        mid = batch["messageId"]
        assistant = messages[-1]
        skipped_calls = set()
        turn_ctx = replace(ctx, message_id=mid)
        delegated = False
        backgrounded = False
        for pos, call in enumerate(batch["calls"]):
            if abort_event.is_set():
                return
            call_id, name, args = call["id"], call["name"], call["args"]
            recorded_args = call.get("approvedArgs", args)
            async_call = isinstance(recorded_args, dict) and recorded_args.get("mode") == "async"
            can_delegate = turn_ctx.delegate_task is not None and (not delegated or async_call)
            if name == "delegate_task":
                delegated = True
            step_id = f"tool:{batch['turn']}:{pos}"
            turn_ctx.step_id = step_id
            turn_ctx.call_id = call_id
            result = runtime.replay_tool(step_id, call_id, name, args, mid) if runtime else None
            if result is None and runtime and runtime.refresh_cap():
                step = runtime.tool_info(step_id)
                if name != "delegate_task" or not step or step["status"] != "running":
                    skipped_calls.add(call_id)
                    continue
            if result is None:
                policy = tool_registry.replay_policy(name)
                if runtime:
                    runtime.prepare_tool(step_id, call_id, policy)
                yield ev("tool.call", messageId=mid, callId=call_id, toolName=name, args=recorded_args)
                if name not in tools:
                    result = ToolResult(False, error=f"Tool is unavailable in this run: {name}")
                elif name == "delegate_task" and not can_delegate:
                    result = ToolResult(False, error="Only the lead can delegate, once per model response.")
                elif name == "ask_user" and runtime:
                    result = await authorize_tool(name, args, turn_ctx, runtime, step_id, inp.prompt)
                else:
                    latest_user = next((msg["content"] for msg in reversed(messages) if msg["role"] == "user"), inp.prompt)
                    intent = latest_user if isinstance(latest_user, str) else " ".join(
                        block["text"] for block in latest_user if block.get("type") == "text"
                    )
                    approved = await authorize_tool(name, args, turn_ctx, runtime, step_id, intent)
                    if abort_event.is_set():
                        return
                    if isinstance(approved, ToolResult):
                        result = approved
                    else:
                        changed = approved != recorded_args
                        if changed:
                            call["approvedArgs"] = approved
                            assistant["tool_calls"][pos]["function"]["arguments"] = json.dumps(approved, ensure_ascii=False)
                        if runtime:
                            runtime.start_tool(step_id, call_id, policy, save_checkpoint=changed)
                        if changed:
                            yield ev("tool.call", messageId=mid, callId=call_id, toolName=name, args=approved)
                        args = approved
                        turn_ctx.approval_checked = runtime is not None
                        result = await tool_registry.execute(name, args, turn_ctx)
                if runtime:
                    result = runtime.finish_tool(step_id, call_id, policy, name, args, result)
            elif "approvedArgs" in call:
                yield ev("tool.call", messageId=mid, callId=call_id, toolName=name, args=recorded_args)
            value = result.value if result.value is not None else {"error": result.error}
            yield ev("tool.result", messageId=mid, callId=call_id, result=value, isError=not result.ok)
            if result.ok and isinstance(value, dict):
                if name == "write_artifact" and value.get("artifactId"):
                    artifact = get_artifact(value["artifactId"])
                    if artifact:
                        yield ev("artifact.create", artifact=artifact, messageId=mid)
                if name in ("deploy_artifact", "deploy_workspace") and value.get("previewPath"):
                    yield ev("deploy.status", messageId=mid, deployment=value)
            messages.append(tool_message(call_id, result))
            if result.ok and isinstance(value, dict) and value.get("backgrounded"):
                backgrounded = True
                skipped_calls.update(item["id"] for item in batch["calls"][pos + 1:])
                break
        if abort_event.is_set():
            return
        if skipped_calls:
            assistant["tool_calls"] = [call for call in assistant["tool_calls"] if call["id"] not in skipped_calls]
            if not assistant["tool_calls"]:
                assistant.pop("tool_calls")
                if not assistant.get("content"):
                    messages.remove(assistant)
        yield ev("message.end", messageId=mid)
        if runtime:
            if backgrounded:
                runtime.checkpoint["terminal"] = True
            runtime.close_batch(messages)
        batch = None
        if backgrounded:
            break
    yield ev("run.usage", runId=inp.run_id, usage=usage)
