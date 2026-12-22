import asyncio
import os
import time
from collections.abc import AsyncIterator
from contextlib import suppress
from contextlib import aclosing

from app.adapters.multimodal import prepare_images
from app.services.workspace_utils import is_path_within
from app.adapters.external.rpc import RpcError
from app.adapters.external.acp import ACP_KINDS
from app.adapters.external.acp_stream import stream_acp
from app.adapters.external.opencode import stream_opencode
from app.adapters.external.pi import stream_pi
from app.adapters.external.drivers import claude_binary, codex_policy
from app.adapters.runtime_context import with_current_time
from app.adapters.external.history import history_prompt
from app.adapters.types import AdapterInput
from app.observability import trace_step
from app.runner.model_loop import BotAccessRevokedError, assert_bot_access


def codex_config(inp: AdapterInput) -> dict:
    instance = inp.external_session.instance
    config = {"mcp_servers": {"agenthub": {"url": inp.mcp_url, "http_headers": {
        "Authorization": "Bearer " + inp.mcp_server.token}}}}
    if instance.config.apiBaseUrl or instance.apiKey:
        url = instance.config.apiBaseUrl or "https://api.openai.com/v1"
        config.update(model_provider="agenthub", model_providers={"agenthub": {
            "name": "AgentHub", "base_url": url, "wire_api": "responses", "env_key": "OPENAI_API_KEY"}})
    return config


class ExternalProviderAdapter:
    name = "external"

    async def stream(self, inp: AdapterInput, abort_event: asyncio.Event) -> AsyncIterator[dict]:
        session = inp.external_session
        turn_secrets = tuple(v for v in (
            session.instance.apiKey,
            *session.instance.env.values(),
            inp.mcp_server.token if getattr(inp, "mcp_server", None) else None,
        ) if v)
        captured_text: list[str] = []
        last_usage: dict | None = None
        fallback_model = (inp.model_id or "").strip() or session.instance.config.acpAgentId or session.instance.driverKind
        with trace_step(
            "provider.turn",
            as_type="generation",
            conversation_id=inp.conversation_id,
            model=inp.model_id,
            metadata={
                "instance_id": session.instance_id,
                "driver_kind": session.instance.driverKind,
                "agent_id": inp.agent_id,
                "run_id": inp.run_id,
                "workspace_mode": inp.workspace_mode,
                "approval_mode": inp.approval_mode,
            },
            input={"prompt": inp.prompt},
            secrets=turn_secrets,
            abort_event=abort_event,
        ) as obs:
            async with aclosing(self._stream_turn(inp, abort_event)) as events:
                async for entry in events:
                    etype = entry.get("type")
                    if etype == "provider.session.bound":
                        obs.extra_metadata["native_thread_id"] = entry.get("nativeThreadId")
                    elif etype == "run.usage" and isinstance(entry.get("usage"), dict):
                        u = dict(entry["usage"])
                        input_tokens = int(u.get("inputTokens") or 0)
                        output_tokens = int(u.get("outputTokens") or 0)
                        cache_read = int(u.get("cacheReadTokens") or 0)
                        cache_creation = int(u.get("cacheCreationTokens") or 0)
                        model_name = str(u.get("model") or "").strip() or fallback_model
                        normalized = {
                            "inputTokens": input_tokens,
                            "outputTokens": output_tokens,
                            "cacheReadTokens": cache_read,
                            "cacheCreationTokens": cache_creation,
                            "lastInputTokens": int(u.get("lastInputTokens") or input_tokens),
                            **({"model": model_name} if model_name else {}),
                        }
                        if hasattr(session, "history_state"):
                            used = u.get("contextUsed")
                            if used is None and session.instance.driverKind not in ACP_KINDS and session.instance.driverKind != "codex":
                                used = normalized["lastInputTokens"] + output_tokens
                                if session.instance.driverKind == "claude-code-cli":
                                    used += cache_read + cache_creation
                            if used:
                                session.history_state["used"] = used
                        entry = {**entry, "usage": normalized}
                        if model_name:
                            obs.model = model_name
                        if input_tokens or output_tokens or cache_read or cache_creation:
                            last_usage = normalized
                        obs.usage = {
                            k: v for k, v in (
                                ("input", normalized["inputTokens"]),
                                ("output", normalized["outputTokens"]),
                                ("cache_read_input_tokens", normalized["cacheReadTokens"]),
                                ("cache_creation_input_tokens", normalized["cacheCreationTokens"]),
                            ) if isinstance(v, int) and v >= 0
                        }
                    elif etype == "message.end" and last_usage is not None:
                        mid = entry.get("messageId") or inp.external_message_id
                        if mid:
                            yield {
                                "type": "message.usage",
                                "conversationId": inp.conversation_id,
                                "runId": inp.run_id,
                                "messageId": mid,
                                "timestamp": entry.get("timestamp") or int(time.time() * 1000),
                                "usage": {
                                    "inputTokens": last_usage["inputTokens"],
                                    "outputTokens": last_usage["outputTokens"],
                                    "cacheReadTokens": last_usage["cacheReadTokens"],
                                },
                            }
                    elif obs.capture_content and etype == "part.delta":
                        delta = entry.get("delta")
                        if isinstance(delta, dict) and delta.get("type") == "text.append" and isinstance(delta.get("text"), str):
                            captured_text.append(delta["text"])
                    yield entry
            if obs.capture_content:
                obs.output = {"text": "".join(captured_text)}

    async def _stream_turn(self, inp: AdapterInput, abort_event: asyncio.Event) -> AsyncIterator[dict]:
        session = inp.external_session
        client = session.client
        codex = session.instance.driverKind == "codex"
        thread = session.native_thread
        resume = bool(thread)
        common = {"messageId": inp.external_message_id, "conversationId": inp.conversation_id, "runId": inp.run_id}

        def event(kind: str, **data: object) -> dict:
            return {**common, "type": kind, "timestamp": int(time.time() * 1000), **data}

        assert_bot_access(inp)
        if session.instance.driverKind in ACP_KINDS:
            async with aclosing(stream_acp(inp, abort_event, event)) as events:
                async for entry in events:
                    yield entry
            return
        if session.instance.driverKind == "opencode":
            async with aclosing(stream_opencode(inp, abort_event, event)) as events:
                async for entry in events:
                    yield entry
            return
        if session.instance.driverKind == "pi":
            async with aclosing(stream_pi(inp, abort_event, event)) as events:
                async for entry in events:
                    yield entry
            return

        kind_name = session.instance.driverKind
        policy_workspace_mode = "sandbox" if inp.sandbox_required else inp.workspace_mode
        mcp_servers = {"agenthub": {"type": "http", "url": inp.mcp_url,
                                    "headers": {"Authorization": "Bearer " + inp.mcp_server.token}}}
        options = {"cwd": inp.workspace_path}
        if codex:
            options.update(**codex_policy(inp.approval_mode, policy_workspace_mode, codex_config(inp)),
                           baseInstructions=with_current_time(inp.system_prompt))
            if inp.model_id:
                options["model"] = inp.model_id
        elif kind_name in ("cursor", "muse"):
            options.update(
                model=inp.model_id,
                sandbox=policy_workspace_mode == "sandbox",
                approvalMode=inp.approval_mode,
                launchArgs=session.instance.config.launchArgs,
                binaryPath=session.instance.config.binaryPath,
                mcpServers=mcp_servers,
            )
        resolved_model: str | None = (inp.model_id or "").strip() or None
        if thread:
            assert_bot_access(inp)
            try:
                resumed = await client.call("thread/resume" if codex else "thread.resume", {**options, "threadId": thread})
                if isinstance(resumed, dict):
                    server_model = resumed.get("model") or (resumed.get("thread") or {}).get("model")
                    if isinstance(server_model, str) and server_model.strip():
                        resolved_model = server_model.strip()
            except RpcError:
                resume = False
        if not resume:
            assert_bot_access(inp)
            result = await client.call("thread/start" if codex else "thread.ensure", options)
            thread = result["thread"]["id"] if codex else result["id"]
            if isinstance(result, dict):
                server_model = result.get("model") or (result.get("thread") or {}).get("model")
                if isinstance(server_model, str) and server_model.strip():
                    resolved_model = server_model.strip()

        yield event("message.start", agentId=inp.agent_id)
        yield event("provider.session.bound", providerInstanceId=session.instance_id,
                    driverKind=session.instance.driverKind, nativeThreadId=thread, agentId=inp.agent_id)
        prompt = await history_prompt(inp, resume, codex=codex)

        def turn_input(text, attachments, *, steering=False):
            # Cursor and Muse accept images at turn start, but their steering bridges forward only text.
            vision = inp.supports_vision and not (steering and kind_name in ("cursor", "muse"))
            text, encoded = prepare_images(text, attachments, vision)
            if codex:
                root = os.path.realpath(inp.workspace_path)
                images = []
                for attachment, data in encoded:
                    path = os.path.realpath(attachment.abs_path)
                    if is_path_within(path, root):
                        images.append({"type": "localImage", "path": path})
                    else:
                        images.append({"type": "image", "url": f"data:{attachment.mime_type};base64,{data}"})
                return text, images
            return text, [{"data": data, "mimeType": a.mime_type} for a, data in encoded]

        assert_bot_access(inp)
        prompt, images = turn_input(prompt, inp.attachments)
        if codex:
            sandbox_policy = {"type": "readOnly"}
            if options["sandbox"] == "workspace-write":
                sandbox_policy = {"type": "workspaceWrite", "networkAccess": False,
                    "excludeTmpdirEnvVar": policy_workspace_mode == "sandbox",
                    "excludeSlashTmp": policy_workspace_mode == "sandbox"}
            params = {"threadId": thread, "input": [{"type": "text", "text": prompt}, *images],
                      "approvalPolicy": options["approvalPolicy"], "sandboxPolicy": sandbox_policy}
            if effort := inp.provider_options.get("reasoningEffort"):
                params["effort"] = effort
            result = await client.call("turn/start", params)
            turn = result["turn"]["id"]
            if inp.record_turn:
                inp.record_turn(turn)
        else:
            binary = claude_binary(session.instance.config.binaryPath) if kind_name == "claude-code-cli" else session.instance.config.binaryPath
            res = await client.call("turn.start", {"cwd": inp.workspace_path, "threadId": thread, "resume": resume,
                "prompt": prompt, "instructions": with_current_time(inp.system_prompt), "model": inp.model_id,
                "images": images,
                "sandbox": policy_workspace_mode == "sandbox",
                "approvalMode": inp.approval_mode, "launchArgs": session.instance.config.launchArgs,
                "effort": inp.provider_options.get("reasoningEffort"),
                "binaryPath": binary,
                "mcpServers": mcp_servers})
            turn = res.get("turnId") if isinstance(res, dict) else None
            if turn and inp.record_turn:
                inp.record_turn(turn)

        parts = {}
        claude_auth_failed = False
        message_ids = {}
        saw_runtime_usage = False
        codex_turn_usage = {"inputTokens": 0, "outputTokens": 0, "cacheReadTokens": 0, "cacheCreationTokens": 0}
        codex_prev_total: dict | None = None
        incoming = asyncio.create_task(client.notifications.get())
        local = asyncio.create_task(inp.provider_events.get())
        stopped = asyncio.create_task(abort_event.wait())
        revoked_event = asyncio.Event()
        revoked_reason: list[str] = []
        async def steer() -> None:
            while True:
                await asyncio.sleep(0.25)
                if not inp.next_steer or not (item := inp.next_steer()):
                    continue
                item_id, text, attachments = item
                delivered = False
                try:
                    if inp.verify_bot_access is not None:
                        allowed, reason = inp.verify_bot_access()
                        if not allowed:
                            revoked_reason.append(reason or "Bot 长期记忆或授权已变更，请重新发起运行")
                            revoked_event.set()
                            return
                    text, extra = turn_input(text, attachments, steering=True)
                    if codex:
                        await client.call("turn/steer", {"threadId": thread, "expectedTurnId": turn,
                                                        "input": [{"type": "text", "text": text}, *extra]})
                    else:
                        await client.call("turn.steer", {"text": text, "images": extra})
                    delivered = True
                finally:
                    inp.finish_steer(item_id, delivered)
        steering = asyncio.create_task(steer())
        revoked = asyncio.create_task(revoked_event.wait())
        finished = False
        try:
            while not finished:
                done, _ = await asyncio.wait([incoming, local, stopped, revoked], return_when=asyncio.FIRST_COMPLETED)
                if revoked in done:
                    raise BotAccessRevokedError(revoked_reason[0] if revoked_reason else "Bot 长期记忆或授权已变更，请重新发起运行")
                if stopped in done:
                    break
                if local in done:
                    kind, data = local.result()
                    yield event(kind, **data)
                    local = asyncio.create_task(inp.provider_events.get())
                if incoming not in done:
                    continue
                frame = incoming.result()
                incoming = asyncio.create_task(client.notifications.get())
                if frame is None:
                    raise RpcError(client.diagnostic("Provider exited before completing the turn", include_stderr=True))
                method, p = frame["method"], frame.get("params", {})
                if p.get("threadId", thread) != thread:
                    continue
                if codex and turn and p.get("turnId", turn) != turn:
                    continue
                delta = None
                if method in ("item/agentMessage/delta", "item/reasoning/summaryTextDelta", "item/reasoning/textDelta"):
                    delta = (p["itemId"], "text" if "agentMessage" in method else "thinking", p["delta"])
                elif method == "turn/plan/updated":
                    yield event("provider.plan.updated", steps=[{"id": str(i), "title": s["step"],
                        "status": {"inProgress": "in_progress"}.get(s["status"], s["status"])}
                        for i, s in enumerate(p["plan"])])
                elif method in ("item/started", "item/completed"):
                    item = p["item"]
                    typ = item["type"]
                    if typ == "collabAgentToolCall":
                        yield event("provider.subagent.updated", subagentId=item["id"], title=item.get("tool", typ),
                                    status="running" if method == "item/started" else "completed")
                    elif typ in ("commandExecution", "fileChange", "mcpToolCall"):
                        if method == "item/started":
                            yield event("tool.call", callId=item["id"], toolName=item.get("tool", typ),
                                        args=item.get("arguments") or {"command": item.get("command"), "changes": item.get("changes")})
                        else:
                            yield event("tool.result", callId=item["id"], result=item.get("result", item.get("aggregatedOutput")),
                                        isError=item.get("status") in ("failed", "declined"))
                elif method in ("item/commandExecution/outputDelta", "item/fileChange/outputDelta"):
                    yield event("tool.output.delta", callId=p["itemId"], stream="stdout", chunk=p["delta"],
                                elapsedMs=0, truncated=False)
                elif method == "thread/tokenUsage/updated":
                    token_usage = p.get("tokenUsage") or {}
                    if hasattr(session, "history_state"):
                        for key, field in (("modelContextWindow", "window"), ("autoCompactThreshold", "threshold")):
                            value = token_usage.get(key)
                            if type(value) is int and value > 0:
                                session.history_state[field] = value
                    last = token_usage.get("last") if isinstance(token_usage.get("last"), dict) else {}
                    if hasattr(session, "history_state"):
                        used = last.get("totalTokens")
                        if type(used) is not int:
                            used = int(last.get("inputTokens") or 0) + int(last.get("outputTokens") or 0)
                        session.history_state["used"] = max(0, used)
                    total = token_usage.get("total") if isinstance(token_usage.get("total"), dict) else None
                    if codex_prev_total is None:
                        delta_in = int(last.get("inputTokens") or 0)
                        delta_out = int(last.get("outputTokens") or 0)
                        delta_cache = int(last.get("cachedInputTokens") or 0)
                        if total is not None:
                            codex_prev_total = dict(total)
                    elif total is not None:
                        delta_in = max(0, int(total.get("inputTokens") or 0) - int(codex_prev_total.get("inputTokens") or 0))
                        delta_out = max(0, int(total.get("outputTokens") or 0) - int(codex_prev_total.get("outputTokens") or 0))
                        delta_cache = max(0, int(total.get("cachedInputTokens") or 0) - int(codex_prev_total.get("cachedInputTokens") or 0))
                        if delta_in or delta_out or delta_cache:
                            codex_prev_total = dict(total)
                    else:
                        delta_in = int(last.get("inputTokens") or 0)
                        delta_out = int(last.get("outputTokens") or 0)
                        delta_cache = int(last.get("cachedInputTokens") or 0)
                    if delta_in or delta_out or delta_cache:
                        codex_turn_usage["inputTokens"] += delta_in
                        codex_turn_usage["outputTokens"] += delta_out
                        codex_turn_usage["cacheReadTokens"] += delta_cache
                        yield event("run.usage", usage={
                            **codex_turn_usage,
                            "lastInputTokens": int(last.get("inputTokens") or 0) or delta_in,
                            **({"model": resolved_model} if resolved_model else {}),
                        })
                elif method == "account/rateLimits/updated":
                    if inp.record_usage:
                        inp.record_usage(p)
                elif method == "turn/completed" and p["turn"]["id"] == turn:
                    if p["turn"]["status"] != "completed":
                        raise RpcError("Codex turn " + p["turn"]["status"])
                    finished = True
                elif method == "runtime.error":
                    raise RpcError(client.diagnostic(p["message"], include_stderr=True))
                elif method == "runtime.event":
                    typ = p["type"]
                    if typ == "stream_event":
                        raw = p["event"]
                        if raw["type"] == "message_start":
                            msg_info = raw.get("message") or {}
                            message_ids[p.get("parent_tool_use_id")] = msg_info["id"]
                            if isinstance(msg_info.get("model"), str) and msg_info["model"].strip():
                                resolved_model = msg_info["model"].strip()
                        if raw["type"] == "content_block_delta":
                            block = raw["delta"]
                            for kind in ("thinking", "text"):
                                if kind in block:
                                    delta = ((message_ids.get(p.get("parent_tool_use_id")), raw["index"], kind), kind, block[kind])
                    elif typ == "assistant":
                        if kind_name == "claude-code-cli" and p.get("error") == "authentication_failed":
                            claude_auth_failed = True
                        msg_model = (p.get("message") or {}).get("model")
                        if isinstance(msg_model, str) and msg_model.strip():
                            resolved_model = msg_model.strip()
                        for b in p["message"]["content"]:
                            if b["type"] == "tool_use":
                                yield event("tool.call", callId=b["id"], toolName=b["name"], args=b["input"])
                    elif typ == "user" and isinstance(p["message"]["content"], list):
                        for b in p["message"]["content"]:
                            if b["type"] == "tool_result":
                                yield event("tool.result", callId=b["tool_use_id"], result=b.get("content"), isError=b.get("is_error", False))
                    elif typ == "system" and p.get("subtype") in ("task_started", "task_notification"):
                        yield event("provider.subagent.updated", subagentId=p["task_id"], title=p.get("description", "Task"),
                                    status=p.get("status", "running"), summary=p.get("summary"))
                    elif typ == "text_delta" and p.get("text"):
                        delta = ((p.get("itemId") or "text", "text"), "text", str(p["text"]))
                    elif typ == "thinking_delta" and p.get("text"):
                        delta = ((p.get("itemId") or "thinking", "thinking"), "thinking", str(p["text"]))
                    elif typ == "tool_call":
                        yield event("tool.call", callId=str(p.get("callId") or ""),
                                    toolName=str(p.get("toolName") or "tool"),
                                    args=p.get("args") if isinstance(p.get("args"), dict) else {})
                    elif typ == "tool_output":
                        yield event("tool.output.delta", callId=str(p.get("callId") or ""), stream="stdout",
                                    chunk=str(p.get("chunk") or ""), elapsedMs=0, truncated=False)
                    elif typ == "tool_result":
                        yield event("tool.result", callId=str(p.get("callId") or ""),
                                    result=p.get("result"), isError=bool(p.get("isError")))
                    elif typ == "subagent":
                        yield event("provider.subagent.updated", subagentId=str(p.get("subagentId") or ""),
                                    title=str(p.get("title") or "Subagent"),
                                    status=str(p.get("status") or "running"), summary=p.get("summary"))
                    elif typ == "plan":
                        yield event("provider.plan.updated", steps=p.get("steps") or [])
                    elif typ == "usage":
                        u = p.get("usage") or {}
                        parsed = {
                            "inputTokens": int(u.get("inputTokens", u.get("input_tokens", 0)) or 0),
                            "outputTokens": int(u.get("outputTokens", u.get("output_tokens", 0)) or 0),
                            "cacheReadTokens": int(u.get("cacheReadTokens", u.get("cachedTokens", u.get("cache_read_input_tokens", 0))) or 0),
                            "cacheCreationTokens": int(u.get("cacheCreationTokens", u.get("cacheWriteTokens", u.get("cache_creation_input_tokens", 0))) or 0),
                        }
                        if any(parsed.values()):
                            saw_runtime_usage = True
                            yield event("run.usage", usage={
                                **parsed,
                                **({"model": resolved_model} if resolved_model else {}),
                            })
                    elif typ == "rate_limit":
                        if inp.record_usage:
                            inp.record_usage(p.get("rateLimit"))
                    elif typ == "result":
                        if p.get("is_error") or (p.get("subtype") and p["subtype"] != "success"):
                            if claude_auth_failed:
                                raise RpcError("Claude Code 认证失败，请在「设置 → 本机 Agent」检查登录状态和服务配置。")
                            raise RpcError(client.diagnostic("Provider turn failed: " + "; ".join(p.get("errors") or []),
                                                             include_stderr=True))
                        usage = p.get("usage") or {}
                        model_usage = p.get("modelUsage") if isinstance(p.get("modelUsage"), dict) else None
                        if isinstance(p.get("model"), str) and p["model"].strip():
                            resolved_model = p["model"].strip()
                        elif not resolved_model and model_usage:
                            first_model = next((k for k in model_usage if isinstance(k, str) and k.strip()), None)
                            if first_model:
                                resolved_model = first_model.strip()
                        if model_usage and hasattr(session, "history_state"):
                            model_info = model_usage.get(resolved_model)
                            if isinstance(model_info, dict):
                                window = model_info.get("contextWindow")
                                if type(window) is int and window > 0:
                                    session.history_state["window"] = window
                        turn_id = p.get("uuid") or p.get("turnId")
                        if inp.record_turn and turn_id:
                            inp.record_turn(turn_id)
                        parsed = {
                            "inputTokens": int(usage.get("input_tokens", usage.get("inputTokens", 0)) or 0),
                            "outputTokens": int(usage.get("output_tokens", usage.get("outputTokens", 0)) or 0),
                            "cacheReadTokens": int(usage.get("cache_read_input_tokens", usage.get("cacheReadTokens", usage.get("cachedTokens", 0))) or 0),
                            "cacheCreationTokens": int(usage.get("cache_creation_input_tokens", usage.get("cacheCreationTokens", usage.get("cacheWriteTokens", 0))) or 0),
                        }
                        if not any(parsed.values()) and model_usage:
                            for m_rec in model_usage.values():
                                if not isinstance(m_rec, dict):
                                    continue
                                parsed["inputTokens"] += int(m_rec.get("inputTokens", m_rec.get("input_tokens", 0)) or 0)
                                parsed["outputTokens"] += int(m_rec.get("outputTokens", m_rec.get("output_tokens", 0)) or 0)
                                parsed["cacheReadTokens"] += int(m_rec.get("cacheReadInputTokens", m_rec.get("cacheReadTokens", m_rec.get("cache_read_input_tokens", 0))) or 0)
                                parsed["cacheCreationTokens"] += int(m_rec.get("cacheCreationInputTokens", m_rec.get("cacheCreationTokens", m_rec.get("cache_creation_input_tokens", 0))) or 0)
                        if any(parsed.values()):
                            yield event("run.usage", usage={
                                **parsed,
                                **({"model": resolved_model} if resolved_model else {}),
                            })
                        finished = True
                    elif typ == "rate_limit_event":
                        if inp.record_usage:
                            inp.record_usage(p.get("rate_limit_info"))
                if delta:
                    key, kind, value = delta
                    if key not in parts:
                        parts[key] = len(parts)
                        yield event("part.start", partIndex=parts[key], part={"type": kind, "content": ""})
                    yield event("part.delta", partIndex=parts[key], delta={"type": kind + ".append", "text": value})
            if finished:
                for index in parts.values():
                    yield event("part.end", partIndex=index)
                yield event("message.end")
        finally:
            for task in (incoming, local, stopped, steering, revoked):
                task.cancel()
            await asyncio.gather(incoming, local, stopped, steering, revoked, return_exceptions=True)
            if not finished:
                with suppress(RpcError, OSError, TimeoutError):
                    await client.call("turn/interrupt" if codex else "turn.interrupt",
                                      {"threadId": thread, "turnId": turn}, timeout=1)
