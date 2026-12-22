from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, AsyncIterator, Protocol

from app.tools.types import DelegationHandler

if TYPE_CHECKING:
    from app.runner.durable_runtime import DurableRuntime


@dataclass
class AdapterAttachment:
    id: str
    file_name: str
    mime_type: str
    kind: str  # 'image' | 'file'
    abs_path: str


@dataclass
class AdapterInput:
    agent_id: str
    conversation_id: str
    run_id: str
    prompt: str
    workspace_path: str
    system_prompt: str
    api_key: str | None
    api_base_url: str | None
    model_id: str | None
    tool_names: list[str]
    attachments: list[AdapterAttachment] = field(default_factory=list)
    history: list[dict[str, Any]] = field(default_factory=list)
    model_provider: str | None = None
    supports_vision: bool = False
    delegate_task: DelegationHandler | None = None
    runtime: DurableRuntime | None = None
    provider_options: dict = field(default_factory=dict)
    external_session: Any = None
    mcp_server: Any = None
    provider_events: asyncio.Queue | None = None
    external_message_id: str | None = None
    workspace_mode: str = "sandbox"
    approval_mode: str = "ask"
    session_scope_key: str = "conversation"
    mcp_url: str | None = None
    record_usage: Any = None
    record_turn: Any = None
    next_steer: Any = None
    finish_steer: Any = None
    on_provider_thread: Any = None
    sandbox_required: bool = False
    bot_context: dict[str, Any] | None = None
    verify_bot_access: Any = None
    history_max_tokens: int | None = None


class AgentPlatformAdapter(Protocol):
    name: str

    def stream(self, inp: AdapterInput, abort_event: asyncio.Event) -> AsyncIterator[dict[str, Any]]: ...
