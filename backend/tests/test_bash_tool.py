import asyncio
import sys
import time

import pytest

from app.tools import registry
from app.tools.types import ToolContext
from app.tools.command_scope import MAX_LOG_BYTES, CommandProcess, command_scopes


@pytest.mark.skipif(sys.platform != "win32", reason="Windows reload worker uses a Selector loop")
def test_bash_runs_in_windows_selector_loop(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(
        registry, "get_workspace_for_conversation",
        lambda _: {"mode": "sandbox", "rootPath": str(tmp_path)},
    )

    async def echo():
        context = ToolContext("test", str(tmp_path), "test", "test", asyncio.Event())
        result = await registry.tool_registry.execute("bash", {"command": "echo hi"}, context)
        assert result.ok, repr(result.error)
        assert result.value["stdout"].strip() == "hi"
        assert result.value["cwd"] == str(tmp_path)

    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(echo())


@pytest.mark.asyncio
async def test_flooding_command_has_bounded_logs_and_responsive_cancellation(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    command = "while ($true) { [Console]::Write(('x' * 65536)) }" if sys.platform == "win32" else "while :; do printf '%65536s' x; done"
    ctx = ToolContext("stress", str(tmp_path), "test", "stress", asyncio.Event(), call_id="stress-call")
    process = CommandProcess(command, str(tmp_path), 30, ctx)
    await process.start()
    try:
        async with asyncio.timeout(15):
            while process.output_bytes < MAX_LOG_BYTES + 1024 * 1024:
                await asyncio.sleep(0.05)
        started = time.monotonic()
        process.cancelled.set()
        result = await asyncio.shield(process.task)
        assert time.monotonic() - started < 0.5
        assert result.value["aborted"]
        assert process.path.stat().st_size == MAX_LOG_BYTES
        assert len(result.value["stdout"].encode()) <= 32768
        assert process.returncode() is not None
    finally:
        process.cancelled.set()
        await asyncio.shield(process.task)
        command_scopes.release(ctx.run_id)
