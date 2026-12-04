from typing import Any

from app.sandbox.base import Sandbox, SandboxProvider


def get_sandbox_provider() -> SandboxProvider:
    from app.sandbox.local import local_provider

    return local_provider


def get_sandbox_for_workspace(workspace: dict[str, Any]) -> Sandbox:
    return get_sandbox_provider().acquire(workspace)
