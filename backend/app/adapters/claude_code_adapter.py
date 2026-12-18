from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import aclosing

from anthropic import AsyncAnthropic

from app.adapters.runtime_context import with_current_time
from app.adapters.multimodal import VISION_SAFE_MIMES, build_openai_user_content
from app.adapters.types import AdapterInput
from app.observability import anthropic_usage, trace_step
from app.runner.model_loop import ModelTurn, run_model_loop
from app.services.settings_service import get_effective_anthropic_base_url, get_effective_api_key
from app.tools.registry import tool_registry
from app.tools.types import WORKSPACE_TOOL_NAMES

DEFAULT_CLAUDE_MODEL = "claude-sonnet-4-20250514"


def anthropic_messages(messages: list[dict]) -> list[dict]:
    serialized: list[dict] = []
    for message in messages:
        role = message["role"]
        content = message.get("content")
        if role == "tool":
            role = "user"
            blocks = [{
                "type": "tool_result", "tool_use_id": message["tool_call_id"],
                "content": content, "is_error": message.get("isError", False),
            }]
        else:
            blocks = [{"type": "text", "text": content}] if isinstance(content, str) and content else []
            if isinstance(content, list):
                for block in content:
                    if block["type"] == "text" and block["text"].strip():
                        blocks.append(block)
                    elif block["type"] == "image_url":
                        header, _, data = block["image_url"]["url"].partition(",")
                        if not data or header not in {f"data:{mime};base64" for mime in VISION_SAFE_MIMES}:
                            continue
                        blocks.append({"type": "image", "source": {
                            "type": "base64", "media_type": header[5:].split(";")[0], "data": data,
                        }})
            for call in message.get("tool_calls") or []:
                function = call["function"]
                try:
                    arguments = json.loads(function.get("arguments"))
                except (TypeError, ValueError):
                    arguments = None
                blocks.append({
                    "type": "tool_use", "id": call["id"], "name": function["name"],
                    "input": arguments if isinstance(arguments, dict) else {},
                })
        if not blocks:
            continue
        if serialized and serialized[-1]["role"] == role:
            serialized[-1]["content"].extend(blocks)
        else:
            serialized.append({"role": role, "content": blocks})
    return serialized


class ClaudeCodeAdapter:
    name = "claude-code"

    async def stream(self, inp: AdapterInput, abort_event: asyncio.Event) -> AsyncIterator[dict]:
        api_key = (inp.api_key or "").strip() or get_effective_api_key("anthropic")
        if not api_key:
            raise ValueError("ANTHROPIC_API_KEY not set and agent has no apiKey")
        base_url = (inp.api_base_url or "").strip() or get_effective_anthropic_base_url()
        model_id = (inp.model_id or "").strip() or DEFAULT_CLAUDE_MODEL
        names = inp.tool_names
        if not names and inp.session_scope_key == "conversation":
            names = list(WORKSPACE_TOOL_NAMES)
        tools = tool_registry.resolve(names, can_delegate=inp.delegate_task is not None)

        async with AsyncAnthropic(api_key=api_key, base_url=base_url) as client:
            async def generate(messages: list[dict], allowed: bool, result: ModelTurn) -> AsyncIterator[tuple[str, str]]:
                system = with_current_time(inp.system_prompt)
                payload = anthropic_messages(messages)
                kwargs = {"model": model_id, "max_tokens": 8192, "system": system, "messages": payload}
                if allowed:
                    kwargs["tools"] = [
                        {"name": tool.name, "description": tool.description, "input_schema": tool.parameters}
                        for tool in tools
                    ]
                with trace_step(
                    "anthropic.messages", as_type="generation", model=model_id, metadata={"provider": "anthropic"},
                    input=[{"role": "system", "content": system}, *payload], secrets=(api_key,), abort_event=abort_event,
                ) as generation:
                    async with client.messages.stream(**kwargs) as stream:
                        async for delta in stream.text_stream:
                            result.text += delta
                            yield "text", delta
                        final = await stream.get_final_message()
                    generation.model = final.model
                    usage = anthropic_usage(final.usage)
                    generation.usage = usage
                    result.usage.update({
                        "inputTokens": usage.get("input", 0), "outputTokens": usage.get("output", 0),
                        "cacheReadTokens": usage.get("cache_read_input_tokens", 0),
                        "cacheCreationTokens": usage.get("cache_creation_input_tokens", 0),
                    })
                    result.calls = [
                        {"id": block.id, "name": block.name, "args": block.input}
                        for block in final.content if block.type == "tool_use"
                    ]
                    generation.output = {"role": "assistant", "content": [
                        block.model_dump() for block in final.content
                    ]}

            content = build_openai_user_content(inp.prompt, inp.attachments, supports_vision=inp.supports_vision)
            async with aclosing(run_model_loop(inp, abort_event, model_id, content, [tool.name for tool in tools], generate)) as stream:
                async for event in stream:
                    yield event
