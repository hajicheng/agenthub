from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.tools.types import ToolContext, ToolResult


class Sandbox(ABC):
    """Minimal workspace execution boundary shared by local and future container providers."""

    @abstractmethod
    def read_file(
        self,
        path: str,
        *,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> dict[str, Any]:
        ...

    @abstractmethod
    def write_file(self, path: str, content: str) -> dict[str, Any]:
        ...

    @abstractmethod
    def list_dir(self, path: str = "", *, max_depth: int = 1) -> dict[str, Any]:
        ...

    @abstractmethod
    def glob(self, pattern: str, path: str = "", *, max_results: int = 200) -> dict[str, Any]:
        ...

    @abstractmethod
    def grep(
        self,
        pattern: str,
        path: str = "",
        *,
        include: str | None = None,
        literal: bool = False,
        case_sensitive: bool = True,
        max_results: int = 100,
    ) -> dict[str, Any]:
        ...

    @abstractmethod
    async def execute_command(
        self,
        command: str,
        *,
        timeout: float,
        ctx: ToolContext,
    ) -> ToolResult:
        ...


class SandboxProvider(ABC):
    """Lifecycle and resolution boundary for workspace sandboxes."""

    @abstractmethod
    def acquire(self, workspace: dict[str, Any]) -> Sandbox:
        ...

    def release(self, conversation_id: str) -> None:
        return None
