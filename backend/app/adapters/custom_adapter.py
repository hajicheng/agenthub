from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from contextlib import aclosing
from pathlib import Path
from typing import Any

from openai import AsyncOpenAI

from app.adapters.runtime_context import with_current_time
from app.adapters.types import AdapterAttachment, AdapterInput
from app.observability import openai_usage, trace_step
from app.runner.model_loop import ModelTurn, run_model_loop
from app.services.settings_service import get_effective_api_key
from app.tools.registry import tool_registry

DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_VOLCANO_ARK_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"
MAX_IMAGES_PER_MESSAGE = 5


def _resolve_client_config(
    provider: str, override_key: str | None, api_base_url: str | None
) -> tuple[str, str | None]:
    if provider == "deepseek":
        key = (override_key or "").strip() or get_effective_api_key("deepseek")
        if not key:
            raise ValueError("DEEPSEEK_API_KEY not set and agent has no apiKey")
        return key, (api_base_url or "").strip() or DEFAULT_DEEPSEEK_BASE_URL
    if provider == "volcano-ark":
        key = (override_key or "").strip() or get_effective_api_key("volcano-ark")
        if not key:
            raise ValueError("ARK_API_KEY not set and agent has no apiKey")
        return key, (api_base_url or "").strip() or DEFAULT_VOLCANO_ARK_BASE_URL
    if provider == "openai":
        key = (override_key or "").strip() or get_effective_api_key("openai")
        if not key:
            raise ValueError("OPENAI_API_KEY not set and agent has no apiKey")
        return key, (api_base_url or "").strip() or None
    if provider == "openai-compatible":
        key = (override_key or "").strip()
        base = (api_base_url or "").strip()
        if not base or not key:
            raise ValueError("openai-compatible provider requires apiBaseUrl and apiKey")
        return key, base
    raise ValueError(f'CustomAgentAdapter does not support provider "{provider}"')


def _build_multimodal_content(prompt: str, images: list[AdapterAttachment]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for img in images:
        try:
            b64 = base64.b64encode(Path(img.abs_path).read_bytes()).decode("ascii")
            blocks.append(
                {"type": "image_url", "image_url": {"url": f"data:{img.mime_type};base64,{b64}"}}
            )
        except Exception:
            pass
    return blocks


class CustomAgentAdapter:
    name = "custom"

    async def stream(self, inp: AdapterInput, abort_event: asyncio.Event) -> AsyncIterator[dict]:
        if not inp.model_provider or not inp.model_id:
            raise ValueError("CustomAgentAdapter requires modelProvider and modelId")

        api_key, base_url = _resolve_client_config(inp.model_provider, inp.api_key, inp.api_base_url)
        client = AsyncOpenAI(api_key=api_key, base_url=base_url, max_retries=2)
        tools = tool_registry.resolve(inp.tool_names, can_delegate=inp.delegate_task is not None)
        images = [item for item in inp.attachments if item.kind == "image"][:MAX_IMAGES_PER_MESSAGE]
        content = _build_multimodal_content(inp.prompt, images) if inp.supports_vision and images else inp.prompt

        async def generate(messages: list[dict], allowed: bool, result: ModelTurn) -> AsyncIterator[tuple[str, str]]:
            payload = [
                {"role": "system", "content": with_current_time(inp.system_prompt)},
                *[{key: val for key, val in msg.items() if key != "isError"} for msg in messages],
            ]
            kwargs = {
                "model": inp.model_id, "messages": payload, "stream": True,
                "stream_options": {"include_usage": True},
            }
            if allowed:
                kwargs["tools"] = [
                    {"type": "function", "function": {
                        "name": tool.name, "description": tool.description, "parameters": tool.parameters,
                    }} for tool in tools
                ]
            buffered: dict[int, dict[str, str]] = {}
            finish_reason = None
            with trace_step(
                "chat.completions", as_type="generation", model=inp.model_id,
                metadata={"provider": inp.model_provider}, input=payload, secrets=(api_key,), abort_event=abort_event,
            ) as generation:
                stream = await client.chat.completions.create(**kwargs)
                try:
                    async for chunk in stream:
                        generation.model = getattr(chunk, "model", None) or generation.model
                        usage = getattr(chunk, "usage", None)
                        if usage:
                            raw = usage.model_dump() if hasattr(usage, "model_dump") else {}
                            generation.usage = openai_usage(raw)
                            result.usage.update({
                                "inputTokens": int(raw.get("prompt_tokens") or 0),
                                "outputTokens": generation.usage.get("output", 0),
                                "cacheReadTokens": generation.usage.get("input_cached_tokens", 0),
                            })
                        if not chunk.choices:
                            continue
                        choice = chunk.choices[0]
                        finish_reason = choice.finish_reason or finish_reason
                        delta = choice.delta
                        extra = getattr(delta, "model_extra", None) or {}
                        reasoning = getattr(delta, "reasoning_content", None) or extra.get("reasoning_content")
                        if isinstance(reasoning, str) and reasoning:
                            result.reasoning += reasoning
                            yield "thinking", reasoning
                        if isinstance(delta.content, str) and delta.content:
                            result.text += delta.content
                            yield "text", delta.content
                        for call in delta.tool_calls or []:
                            item = buffered.setdefault(call.index, {"id": "", "name": "", "arguments": ""})
                            if call.id:
                                item["id"] = call.id
                            if call.function:
                                item["name"] = call.function.name or item["name"]
                                item["arguments"] += call.function.arguments or ""
                finally:
                    if close := getattr(stream, "close", None):
                        await close()
                if finish_reason != "stop":
                    for _, item in sorted(buffered.items()):
                        try:
                            args = json.loads(item["arguments"] or "{}")
                        except ValueError:
                            args = None
                        result.calls.append({"id": item["id"], "name": item["name"], "args": args})
                generation.output = {"role": "assistant", "content": result.text or None, "tool_calls": result.calls}

        try:
            async with aclosing(run_model_loop(inp, abort_event, inp.model_id, content, [tool.name for tool in tools], generate)) as stream:
                async for event in stream:
                    yield event
        finally:
            if close := getattr(client, "close", None):
                await close()
