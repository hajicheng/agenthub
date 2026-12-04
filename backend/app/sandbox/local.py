from typing import Any

from app.sandbox.base import Sandbox, SandboxProvider
from app.sandbox.search import glob_in_workspace, grep_in_workspace
from app.services.fs_service import list_dir_in_workspace, read_file_in_workspace, write_file_in_workspace
from app.services.workspace_utils import get_effective_cwd
from app.tools.types import ToolContext, ToolResult


class LocalSandbox(Sandbox):
    def __init__(self, workspace: dict[str, Any]):
        self.workspace = workspace

    def read_file(self, path, *, start_line=None, end_line=None):
        return read_file_in_workspace(self.workspace, path, start_line=start_line, end_line=end_line)

    def write_file(self, path, content):
        return write_file_in_workspace(self.workspace, path, content)

    def list_dir(self, path="", *, max_depth=1):
        return list_dir_in_workspace(self.workspace, path, max_depth=max_depth)

    def glob(self, pattern, path="", *, max_results=200):
        return glob_in_workspace(self.workspace, pattern, path, max_results=max_results)

    def grep(self, pattern, path="", *, include=None, literal=False, case_sensitive=True, max_results=100):
        return grep_in_workspace(self.workspace, pattern, path, include=include, literal=literal,
                                 case_sensitive=case_sensitive, max_results=max_results)

    async def execute_command(self, command: str, *, timeout: float, ctx: ToolContext) -> ToolResult:
        from app.tools.command_scope import CommandProcess

        process = CommandProcess(command, get_effective_cwd(self.workspace), timeout, ctx)
        try:
            await process.start()
            result = await process.foreground()
            if ctx.observation:
                ctx.observation.extra_metadata.update(process.metadata())
                value = result.value or {}
                ctx.observation.status = "backgrounded" if value.get("backgrounded") else value.get("status", "complete")
                if ctx.observation.status in ("aborted", "timed_out") or (value.get("aborted") and not process.killed):
                    ctx.observation.level = "WARNING"
            return result
        except Exception as exc:
            return ToolResult(False, error=f"Workspace shell execution failed: {exc}")


class LocalSandboxProvider(SandboxProvider):
    def acquire(self, workspace: dict[str, Any]) -> Sandbox:
        return LocalSandbox(workspace)


local_provider = LocalSandboxProvider()
