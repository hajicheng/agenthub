from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.observability import trace_step

INTERRUPTED_TOOL = "Tool execution was interrupted before returning a result."


class CompactionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    provider: Literal["inherit", "local", "deepseek", "openai", "anthropic", "volcano-ark"] = "inherit"
    model: str | None = Field(default=None, min_length=1, max_length=200)
    thresholdPercent: int = Field(default=75, ge=40, le=95)
    maxTokens: int = Field(default=4000, ge=500, le=8000)
    fallbackLocal: bool = True

    @model_validator(mode="after")
    def check_model(self) -> CompactionConfig:
        if (self.provider not in ("inherit", "local")) != bool(self.model):
            raise ValueError("Specify a model only for a dedicated provider")
        return self


class GuardrailsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    compaction: CompactionConfig | None = None
    maxTurns: int = Field(default=24, ge=2, le=100)
    loopWindow: int = Field(default=20, ge=2, le=200)
    loopWarning: int = Field(default=3, ge=1)
    loopLimit: int = Field(default=5, ge=2)
    defaultTokenBudget: int | None = Field(default=250_000, ge=1, le=2_147_483_647)
    reviewerProvider: Literal["openai", "anthropic", "deepseek", "volcano-ark"] = "openai"
    reviewerModel: str | None = Field(default=None, min_length=1, max_length=200)
    autoResume: bool = False
    restartLimit: int = Field(default=3, ge=1, le=20)
    steeringConsumption: Literal["one_at_a_time", "all"] = "one_at_a_time"

    @model_validator(mode="after")
    def check_thresholds(self) -> GuardrailsConfig:
        if not self.loopWarning < self.loopLimit <= self.loopWindow:
            raise ValueError("Loop thresholds must satisfy warning < limit <= window")
        return self


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fingerprint(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


class LoopDetector:
    def __init__(self, config: GuardrailsConfig, window: list[str]) -> None:
        self.config = config
        self.window = window

    def observe(self, tool_name: str, args: dict, result: Any, ok: bool) -> tuple[str, dict] | None:
        key = fingerprint({
            "tool_name": tool_name, "normalized_args": args,
            "outcome_class": "success" if ok else "failure",
            "result_fingerprint": fingerprint(result),
        })
        self.window.append(key)
        del self.window[:-self.config.loopWindow]
        count = self.window.count(key)
        if count < self.config.loopWarning or self.config.loopWarning < count < self.config.loopLimit:
            return None
        return ("hard_stop" if count >= self.config.loopLimit else "warn", {
            "tool_name": tool_name, "fingerprint": key, "repeat_count": count,
            "window_size": self.config.loopWindow,
        })


class RunTokenBudget:
    def __init__(self, counters: dict, limit: int | None) -> None:
        self.counters = counters
        self.limit = limit

    def account(self, delta: dict, *, child: bool) -> tuple[str, dict] | None:
        added_input = delta["inputTokens"] + delta.get("cacheCreationTokens", 0)
        added_output = delta["outputTokens"]
        budget = self.counters
        budget["input"] += added_input
        budget["output"] += added_output
        if child:
            budget["child"] += added_input + added_output
        if self.limit is None:
            return None
        total = budget["input"] + budget["output"]
        level = 2 if total >= self.limit else int(total * 5 >= self.limit * 4)
        if level <= budget["level"]:
            return None
        budget["level"] = level
        return ("budget_capped" if level == 2 else "budget_warn", {
            "action": "hard_stop" if level == 2 else "warn",
            "budget_limit": self.limit, "used_input": budget["input"],
            "used_output": budget["output"], "used_total": total,
            "ratio": total / self.limit, "child_run_tokens": budget["child"],
        })


def sanitize_messages_for_provider(messages: list[dict[str, Any]], on_repair: Callable[[], None] | None = None) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    counts = {"repaired_dangling_count": 0, "dropped_orphan_count": 0, "relabeled_id_count": 0}
    reserved = {
        call["id"] for message in messages for call in message.get("tool_calls") or []
        if isinstance(call.get("id"), str) and call["id"].strip()
    }
    emitted: set[str] = set()
    idx = 0
    while idx < len(messages):
        message = messages[idx]
        if message.get("role") == "tool":
            counts["dropped_orphan_count"] += 1
            idx += 1
            continue
        calls = message.get("tool_calls") if message.get("role") == "assistant" else None
        if not calls:
            cleaned.append(message)
            idx += 1
            continue
        fixed_calls, results = [], []
        assistant_idx = idx
        idx += 1
        while idx < len(messages) and messages[idx].get("role") == "tool":
            results.append(messages[idx])
            idx += 1
        cleaned.append({**message, "tool_calls": fixed_calls})
        for pos, call in enumerate(calls):
            original_id = call.get("id")
            blank = not isinstance(original_id, str) or not original_id.strip()
            call_id = original_id
            if blank or original_id in emitted:
                call_id = f"synth_tc_{assistant_idx}_{pos}"
                while call_id in reserved or call_id in emitted:
                    call_id += "_"
                counts["relabeled_id_count"] += 1
            emitted.add(call_id)
            fixed_calls.append({**call, "id": call_id})
            for result_pos, result in enumerate(results):
                result_id = result.get("tool_call_id")
                if result_id == original_id or (blank and (result_id is None or not str(result_id).strip())):
                    cleaned.append({**results.pop(result_pos), "tool_call_id": call_id})
                    break
            else:
                counts["repaired_dangling_count"] += 1
                cleaned.append({
                    "role": "tool", "tool_call_id": call_id,
                    "content": json.dumps({"error": INTERRUPTED_TOOL}), "isError": True,
                })
        counts["dropped_orphan_count"] += len(results)
    if any(counts.values()):
        with trace_step("guardrail.dangling_repair", metadata=counts) as observation:
            observation.level = "WARNING"
        if on_repair:
            on_repair()
    return cleaned
