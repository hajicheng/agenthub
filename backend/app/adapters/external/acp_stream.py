from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress

from app.adapters.multimodal import prepare_images
from app.adapters.external.acp import AcpSessionRuntime, prompt_blocks
from app.adapters.external.rpc import RpcError
from app.adapters.runtime_context import with_current_time
from app.adapters.external.history import history_prompt
from app.adapters.types import AdapterInput
from app.runner.model_loop import BotAccessRevokedError, assert_bot_access

STATUSES = {"pending": "pending", "in_progress": "running", "running": "running",
            "completed": "completed", "failed": "failed", "cancelled": "cancelled", "canceled": "cancelled"}
USAGE_FIELDS = {
    "inputTokens": ("inputTokens", "input_tokens"),
    "outputTokens": ("outputTokens", "output_tokens"),
    "cacheReadTokens": ("cacheReadTokens", "cache_read_tokens", "cachedInputTokens", "cached_input_tokens", "cache_read_input_tokens"),
    "cacheCreationTokens": ("cacheCreationTokens", "cache_creation_tokens", "cache_write_tokens", "cache_creation_input_tokens"),
}


def antigravity_children(name: str, args: dict) -> list[tuple[str, str]]:
    if "invoke_subagent" in name.lower():
        entries = args.get("Subagents") or [args]
        if not isinstance(entries, list):
            return []
        return [(entry["Role"], entry["Prompt"]) for entry in entries[:64]
                if isinstance(entry, dict) and isinstance(entry.get("Role"), str) and isinstance(entry.get("Prompt"), str)]
    if "swarm" in name.lower() and args.get("action") == "add":
        name, brief = args.get("name") or "Swarm worker", args.get("brief") or ""
        tasks = args.get("tasks") or []
        if not isinstance(tasks, list):
            return []
        count = args.get("n") if isinstance(args.get("n"), int) else 0
        return [(f"{name} {i + 1}", str(tasks[i]) if i < len(tasks) else brief)
                for i in range(min(64, max(count, len(tasks), 1)))]
    return []


class Projection:
    def __init__(self, runtime: AcpSessionRuntime, inp: AdapterInput) -> None:
        self.runtime, self.inp = runtime, inp
        self.parts: dict[str, int] = {}
        self.last_kind = ""
        self.tools: dict[str, dict] = {}
        self.completed: set[str] = set()
        self.counters = dict.fromkeys(USAGE_FIELDS, 0)
        self.usage_seen = False
        self.measured_context = False

    def usage(self, record: object) -> dict | None:
        if not isinstance(record, dict):
            return None
        values = {}
        for field, names in USAGE_FIELDS.items():
            for name in names:
                count = record.get(name)
                if type(count) is int and count >= 0:
                    values[field] = count
                    break
        counters = {**self.counters, **values}
        if not values or (self.usage_seen and self.counters == counters):
            return None
        if hasattr(self.inp.external_session, "history_state") and not self.measured_context and counters["inputTokens"]:
            self.inp.external_session.history_state["used"] = counters["inputTokens"] + counters["outputTokens"]
        self.usage_seen = True
        self.counters = counters
        return counters

    def notification(self, frame: dict, thread: str):
        params = frame.get("params", {})
        if params.get("sessionId") != thread:
            return
        if frame["method"] == "session/update":
            yield from self.events(params["update"])
        elif frame["method"].removeprefix("_") == "github.com/copilot/sessionEvent" and self.runtime.vendor == "copilot-acp":
            data = params.get("data") or {}
            child = params.get("agentId") or data.get("toolCallId")
            status = {"subagent.started": "running", "subagent.completed": "completed",
                      "subagent.failed": "failed"}.get(params.get("type"))
            if child and status:
                yield "provider.subagent.updated", {"subagentId": child, "status": status,
                    "title": data.get("name") or data.get("agentDisplayName") or child}

    def events(self, update: dict):
        kind = update.get("sessionUpdate")
        vendor = self.runtime.vendor
        meta = update.get("_meta") or {}
        child = update.get("subagentId") or update.get("agentId")
        for namespace in ("github.com/copilot", "copilot", "kiro", "claude", "antigravity", "devin",
                          "droid", "kimi", "omp", "opencode", "mistral"):
            ext = meta.get(namespace)
            if isinstance(ext, dict):
                child = child or ext.get("subagentId") or ext.get("agentId")
        if vendor == "devin-acp":
            for key, status in (("cognition.ai/subagent_completed", "completed"), ("cognition.ai/subagent_started", "running")):
                activity = meta.get(key)
                if isinstance(activity, dict) and (identifier := activity.get("agentId")):
                    yield "provider.subagent.updated", {"subagentId": identifier,
                        "title": activity.get("title") or activity.get("task") or identifier,
                        "status": "failed" if activity.get("success") is False else status,
                        "summary": activity.get("summary")}
                    break
            parent = (meta.get("cognition.ai/subagent_context") or {}).get("parentAgentId")
            if parent and parent != "root":
                child = child or parent
        if kind == "session_info_update" and (turn := meta.get("kiro", {}).get("userMessageId")) and self.inp.record_turn:
            self.inp.record_turn(turn)
        if kind in ("subagent_update", "subagent_started", "subagent_completed") or child:
            child = child or update.get("id") or update.get("sessionId")
            if child:
                state = update.get("state") or {}
                end = state.get("stopReason") if isinstance(state, dict) else None
                status = STATUSES.get(update.get("status"), "failed" if end == "error" else
                    "cancelled" if end == "cancelled" else "completed" if end or kind == "subagent_completed" else "running")
                text = (update.get("content") or {}).get("text") if isinstance(update.get("content"), dict) else None
                yield "provider.subagent.updated", {"subagentId": child, "title": update.get("title") or update.get("name") or child,
                      "status": "running" if status == "pending" else status, "summary": update.get("summary") or text}
                if kind in ("agent_message_chunk", "agent_thought_chunk"):
                    return
        if kind in ("agent_message_chunk", "agent_thought_chunk", "agent_message"):
            content = update.get("content") or {}
            if content.get("type") != "text":
                return
            part = "thinking" if kind == "agent_thought_chunk" else "text"
            if self.last_kind != part:
                if self.last_kind:
                    yield "part.end", {"partIndex": self.parts[self.last_kind]}
                self.parts[part] = max(self.parts.values(), default=-1) + 1
                self.last_kind = part
                yield "part.start", {"partIndex": self.parts[part], "part": {"type": part, "content": ""}}
            yield "part.delta", {"partIndex": self.parts[part], "delta": {"type": part + ".append", "text": content["text"]}}
        elif kind in ("tool_call", "tool_call_update"):
            identifier = update["toolCallId"]
            if self.last_kind:
                yield "part.end", {"partIndex": self.parts[self.last_kind]}
                self.last_kind = ""
            old = self.tools.get(identifier)
            tool = {**(old or {}), **{k: v for k, v in update.items() if v is not None}}
            self.tools[identifier] = tool
            args = tool.get("rawInput")
            name = tool.get("name") or tool.get("title") or tool.get("kind") or "ACP tool"
            if old is None or args != old.get("rawInput"):
                yield "tool.call", {"callId": identifier, "toolName": name, "args": args or {}}
            status = tool.get("status")
            result = tool.get("rawOutput", tool.get("content"))
            if vendor == "antigravity" and isinstance(args, dict):
                for index, (title, task) in enumerate(antigravity_children(name, args)):
                    yield "provider.subagent.updated", {"subagentId": f"{identifier}:{index}", "title": title,
                        "status": "failed" if status == "failed" else "cancelled" if status in ("cancelled", "canceled") else "running",
                        "summary": task}
            if vendor == "claude-acp" and name in ("Agent", "Task") and isinstance(args, dict) and args.get("prompt"):
                background = (tool.get("_meta") or {}).get("claudeCode", {}).get("toolResponse", {}).get("isAsync")
                status_name = "running" if status == "completed" and (background or args.get("run_in_background")) else STATUSES.get(status, "running")
                yield "provider.subagent.updated", {"subagentId": identifier, "title": args.get("description") or args["prompt"],
                    "status": status_name}
            if vendor == "fx" and isinstance(args, dict):
                request = args.get("request", args)
                if request.get("action") in ("run", "message") and "subagent" in name.lower():
                    yield "provider.subagent.updated", {"subagentId": identifier, "title": request.get("task") or
                        request.get("agent") or name, "status": STATUSES.get(status, "running"),
                        "summary": result if isinstance(result, str) else None}
            if status in ("completed", "failed", "cancelled", "canceled") and identifier not in self.completed:
                self.completed.add(identifier)
                yield "tool.result", {"callId": identifier, "result": result, "isError": status != "completed"}
        elif kind == "plan":
            yield "provider.plan.updated", {"steps": [{"id": str(i), "title": item["content"],
                "status": item.get("status", "pending")} for i, item in enumerate(update.get("entries") or [])]}
        elif kind == "usage_update":
            record = update.get("usage") or update
            if isinstance(record, dict) and hasattr(self.inp.external_session, "history_state"):
                for key, field in (("used", "used"), ("size", "window"), ("autoCompactThreshold", "threshold")):
                    value = record.get(key)
                    if type(value) is int and value > 0:
                        self.inp.external_session.history_state[field] = value
                        if field == "used":
                            self.measured_context = True
            if self.inp.record_usage and update.get("_meta", {}).get("rateLimits"):
                self.inp.record_usage(update["_meta"]["rateLimits"])
            if (counters := self.usage(record)) is not None:
                yield "run.usage", {"usage": counters}


async def stream_acp(inp: AdapterInput, abort: asyncio.Event, event) -> AsyncIterator[dict]:
    session = inp.external_session
    client = session.client
    runtime = AcpSessionRuntime(client, session.instance, inp.workspace_path)
    if abort.is_set():
        return
    yield event("message.start", agentId=inp.agent_id)
    thread, resumed, state = await runtime.open(session.native_thread, runtime.mcp(inp.mcp_url, inp.mcp_server.token))
    if inp.on_provider_thread:
        inp.on_provider_thread(thread)
    yield event("provider.session.bound", providerInstanceId=session.instance_id,
                driverKind=session.instance.driverKind, nativeThreadId=thread, agentId=inp.agent_id)
    await runtime.configure(state, inp.provider_options, inp.model_id)
    context = with_current_time(inp.system_prompt)
    prompt = context + "\n\n" + await history_prompt(inp, resumed)
    assert_bot_access(inp)
    projection = Projection(runtime, inp)
    work = asyncio.create_task(runtime.prompt(prompt_blocks(inp, prompt, client)))
    updates = asyncio.create_task(client.notifications.get())
    local = asyncio.create_task(inp.provider_events.get())
    stopped = asyncio.create_task(abort.wait())
    revoked_event = asyncio.Event()
    revoked_reason: list[str] = []

    async def steer() -> None:
        while runtime.can_steer:
            await asyncio.sleep(0.25)
            if inp.next_steer and (item := inp.next_steer()):
                item_id, text, attachments = item
                delivered = False
                try:
                    if inp.verify_bot_access is not None:
                        allowed, reason = inp.verify_bot_access()
                        if not allowed:
                            revoked_reason.append(reason or "Bot 长期记忆或授权已变更，请重新发起运行")
                            revoked_event.set()
                            return
                    await runtime.steer(prepare_images(text, attachments, False)[0])
                    delivered = True
                except (RpcError, TimeoutError):
                    return
                finally:
                    inp.finish_steer(item_id, delivered)

    steering = asyncio.create_task(steer())
    revoked = asyncio.create_task(revoked_event.wait())
    try:
        while True:
            done, _ = await asyncio.wait([work, updates, local, stopped, revoked], return_when=asyncio.FIRST_COMPLETED)
            if revoked in done:
                raise BotAccessRevokedError(revoked_reason[0] if revoked_reason else "Bot 长期记忆或授权已变更，请重新发起运行")
            if stopped in done:
                return
            if local in done:
                kind, fields = local.result()
                yield event(kind, **fields)
                local = asyncio.create_task(inp.provider_events.get())
            if updates in done:
                frame = updates.result()
                if frame is None and work not in done:
                    raise RpcError(client.diagnostic("ACP process disconnected", include_stderr=True))
                if frame is not None:
                    for kind, fields in projection.notification(frame, thread):
                        yield event(kind, **fields)
                updates = asyncio.create_task(client.notifications.get())
            if work in done:
                result = work.result()
                frames = [updates.result()] if updates.done() else []
                pending = [local.result()] if local.done() else []
                updates.cancel()
                local.cancel()
                frames.extend(client.drain_notifications())
                while not inp.provider_events.empty():
                    pending.append(inp.provider_events.get_nowait())
                for kind, fields in pending:
                    yield event(kind, **fields)
                for frame in frames:
                    if frame is not None:
                        for kind, fields in projection.notification(frame, thread):
                            yield event(kind, **fields)
                if (counters := projection.usage(result.get("usage"))) is not None:
                    yield event("run.usage", usage=counters)
                if result.get("stopReason") == "refusal":
                    raise RpcError("ACP provider refused the request")
                if projection.last_kind:
                    yield event("part.end", partIndex=projection.parts[projection.last_kind])
                yield event("message.end")
                return
    finally:
        if not work.done():
            with suppress(OSError, RpcError, TimeoutError):
                await asyncio.wait_for(runtime.cancel(), 1)
        for task in (work, updates, local, stopped, steering, revoked):
            task.cancel()
        await asyncio.gather(work, updates, local, stopped, steering, revoked, return_exceptions=True)
