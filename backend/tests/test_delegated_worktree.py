import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.adapters.external.adapter import ExternalProviderAdapter
from app.adapters.registry import adapter_registry
from app.db.client import db_read
from app.runner.agent_runner import agent_runner
from app.services.agent_output_service import byte_size
from app.services.external_sessions import external_sessions
from app.services.fs_service import get_workspace_for_conversation
from app.services.hitl_approval import _approval_workspace, baseline
from app.services.worktree_service import WorktreeError, patch, worktrees
from app.tools.registry import tool_registry
from app.tools.types import ToolContext
from test_async_delegation import lead
from test_orchestration_graph import group, install_adapters, next_event, send
from test_workflow_phase2 import git, make_repo


async def test_invalid_repository_and_ref(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(WorktreeError, match="requires a Git repository workspace"):
        await worktrees.create_for_task("conversation", "task", str(empty))
    repo = make_repo(tmp_path / "repo")
    for ref in ("--exec=bad", "unknown", "HEAD~1"):
        with pytest.raises(WorktreeError, match="worktreeBaseRef"):
            await worktrees.create_for_task("conversation", "task", str(repo), ref)
    git(repo, "branch", "initial")
    tree = await worktrees.create_for_task("conversation", "task", str(repo), "initial")
    assert tree["base"] == git(repo, "rev-parse", "initial").strip()
    changed = Path(tree["path"]) / "a.txt"
    changed.write_text("late edit")
    with pytest.raises(WorktreeError, match="uncommitted"):
        await worktrees.cleanup_path(tree["path"])
    changed.write_text("one\n")
    await worktrees.cleanup_path(tree["path"])


def init_workspace(cid):
    repo = Path(get_workspace_for_conversation(cid)["rootPath"])
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q")
    (repo / "a.txt").write_text("original\n")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    return repo


async def test_parallel_worktrees(group, monkeypatch):
    client, url, events = group
    cid = url.split("/")[-1]
    repo = init_workspace(cid)
    await client.patch(url, json={"approvalMode": "full"})
    release = asyncio.Event()

    async def work(abort):
        await release.wait()

    requests = [{"agentId": agent, "task": "Edit", "mode": "async", "isolation": "worktree"}
                for agent in ("ag_pm", "ag_reviewer")]
    model, worker = install_adapters(monkeypatch, [requests, "Waiting", "Done", "Done"], work)
    parent = (await send(client, url))["runIds"][0]
    await next_event(events, "run.end", runId=parent)
    owner = lead(url, parent)
    items = model.tool_results(1)
    assert len(worker.inputs) == 2, items
    assert len({i.workspace_path for i in worker.inputs}) == 2
    execute = tool_registry.execute
    for inp in worker.inputs:
        ctx = ToolContext(cid, str(repo), inp.agent_id, inp.run_id, asyncio.Event(), approval_checked=True)
        path = Path(inp.workspace_path)
        assert path != repo and Path(_approval_workspace(cid, inp.run_id)["rootPath"]) == path
        args = {"path": "a.txt", "content": (inp.agent_id + "\n") * 6000}
        written = await execute("fs_write", args, ctx)
        assert written.ok, written.error
        assert (path / "a.txt").read_text() == args["content"]
        assert inp.agent_id in str((await execute("fs_read", {"path": "a.txt"}, ctx)).value)
        shell = await execute("bash", {"command": "git rev-parse --show-toplevel"}, ctx)
        assert shell.ok and path.as_posix() in str(shell.value), shell
        bad = {**args, "path": "../escape.txt"}
        assert not (await execute("fs_read", {"path": bad["path"]}, ctx)).ok
        assert not (await execute("fs_write", bad, ctx)).ok
        with pytest.raises(PermissionError):
            baseline(cid, "fs_write", bad, run_id=inp.run_id)
    cleanup = {"taskId": items[0]["taskId"]}
    assert not (await execute("worktree_cleanup", cleanup, owner)).ok
    assert (await execute("task_cancel", {"taskId": items[1]["taskId"]}, owner)).ok
    release.set()
    await asyncio.gather(*(agent_runner.wait_for_phase(i.run_id) for i in worker.inputs))
    assert not git(repo, "status", "--porcelain")
    assert (repo / "a.txt").read_text() == "original\n"
    runs = (await execute("list_agent_runs", {"parentRunId": parent}, owner)).value["runs"]
    assert len({r["worktree"]["branch"] for r in runs}) == 2
    for item in items:
        run = {"runId": item["childRunId"]}
        args = {"taskId": item["taskId"]}
        status = (await execute("task_status", args, owner)).value
        tree = status["worktree"]
        assert tree["changedFiles"] == ["a.txt"] and tree["diffTruncated"], tree
        assert "a.txt" in tree["diffStat"]
        assert (await execute("read_agent_output", run, owner)).value["worktree"] == tree
        with db_read() as db:
            stored = db.execute("SELECT worktree_result_json FROM delegated_tasks WHERE id=?", (item["taskId"],)).fetchone()
        assert len(json.loads(stored[0])["diff"].encode()) <= 20000
        assert (await execute("worktree_cleanup", args, owner)).ok
        assert not Path(tree["path"]).exists()
        assert git(repo, "rev-parse", tree["branch"]).strip() == tree["commit"]
        text = ""
        while True:
            page = await execute("read_agent_output", {**run, "view": "diff", "textOffset": len(text)}, owner)
            assert page.ok and byte_size(page.value) <= 30000, page.error
            text += page.value["diff"]
            if not page.value.get("nextTextOffset"):
                break
            assert page.value["nextTextOffset"] == len(text)
        assert len(text) > 30000 and text == patch(str(repo), tree["baseCommit"], tree["commit"])


async def test_failed_sync_task_preserves_edits(group, monkeypatch):
    client, url, events = group
    repo = init_workspace(url.split("/")[-1])
    await client.patch(url, json={"approvalMode": "full"})

    async def fail(abort):
        (Path(worker.inputs[0].workspace_path) / "partial.txt").write_text("partial")
        raise RuntimeError("worker stopped")

    model, worker = install_adapters(monkeypatch, [[
        {"agentId": "ag_pm", "task": "Edit", "isolation": "worktree"},
    ], "Done"], fail)
    parent = (await send(client, url))["runIds"][0]
    await next_event(events, "run.end", runId=parent)
    result, = model.tool_results(1)
    assert result["status"] == "failed" and len(worker.inputs) == 1
    tree = result["worktree"]
    assert git(repo, "show", tree["commit"] + ":partial.txt") == "partial"
    args = {"taskId": result["taskId"]}
    assert not (await tool_registry.execute("worktree_cleanup", args, lead(url, result["childRunId"]))).ok
    assert (await tool_registry.execute("worktree_cleanup", args, lead(url, parent))).ok


async def test_delegate_never_falls_back_to_shared(group, monkeypatch):
    client, url, events = group
    await client.patch(url, json={"approvalMode": "full"})
    request = {"agentId": "ag_pm", "task": "Edit", "isolation": "worktree", "mode": "async"}
    model, worker = install_adapters(monkeypatch, [[request, {**request, "worktreeBaseRef": "--exec=bad"}], "Done"])
    parent = (await send(client, url))["runIds"][0]
    await next_event(events, "run.end", runId=parent)
    first, second = model.tool_results(1)
    assert "Worktree isolation requires a Git repository workspace" in first["error"]
    assert "worktreeBaseRef" in second["error"]
    assert not worker.inputs


async def test_external_worker_uses_task_scope_and_sandbox(group, monkeypatch):
    client, url, events = group
    init_workspace(url.split("/")[-1])
    await client.patch(url, json={"approvalMode": "full"})
    model, worker = install_adapters(monkeypatch, [[
        {"agentId": "ag_pm", "task": "Inspect", "isolation": "worktree"},
    ], "Done"])
    external = ExternalProviderAdapter()
    monkeypatch.setattr(external, "stream", worker.stream)
    original = adapter_registry.get_adapter
    monkeypatch.setattr(adapter_registry, "get_adapter",
                        lambda agent: original(agent) if agent["isOrchestrator"] else external)

    @asynccontextmanager
    async def lease(agent, inp, abort):
        yield SimpleNamespace(client=SimpleNamespace(runtime_secrets=(), file_changes={}),
                              instance=SimpleNamespace(driverKind="codex"))

    monkeypatch.setattr(external_sessions, "lease", lease)
    parent = (await send(client, url))["runIds"][0]
    await next_event(events, "run.end", runId=parent)
    result, = model.tool_results(1)
    assert result["status"] == "complete", result
    inp, = worker.inputs
    assert inp.workspace_path == result["worktree"]["path"]
    assert inp.session_scope_key == "delegate:" + result["taskId"]
    assert inp.workspace_mode == "sandbox" and inp.sandbox_required and inp.approval_mode == "auto"
    assert {"worktree_cleanup", "submit_output"}.isdisjoint(inp.mcp_server.tools)


async def test_follow_up_reuses_checkout_and_protects_active_run(group, monkeypatch):
    client, url, events = group
    repo = init_workspace(url.split("/")[-1])
    await client.patch(url, json={"approvalMode": "full"})
    release = asyncio.Event()

    async def work(abort):
        file = Path(worker.inputs[-1].workspace_path) / "a.txt"
        if len(worker.inputs) == 1:
            file.write_text("first")
        else:
            await release.wait()
            file.write_text(file.read_text() + " second")

    model, worker = install_adapters(monkeypatch, [[
        {"agentId": "ag_pm", "task": "Edit", "isolation": "worktree"},
    ], "Done", "Received"], work)
    parent = (await send(client, url))["runIds"][0]
    await next_event(events, "run.end", runId=parent)
    owner = lead(url, parent)
    first, = model.tool_results(1)
    task = {"taskId": first["taskId"]}
    execute = tool_registry.execute
    follow = await execute("send_to_agent", {**task, "message": "Continue"}, owner)
    assert follow.ok, follow.error
    assert not (await execute("worktree_cleanup", task, owner)).ok
    release.set()
    await agent_runner.wait_for_phase(follow.value["targetRunId"])
    next_task = {"taskId": follow.value["taskId"]}
    status = (await execute("task_status", next_task, owner)).value
    tree = status["worktree"]
    assert status["status"] == "complete"
    for field in ("path", "branch", "baseCommit"):
        assert tree[field] == first["worktree"][field]
    assert git(repo, "show", tree["commit"] + ":a.txt") == "first second"
    with db_read() as db:
        scopes = db.execute("SELECT delegate_scope FROM agent_runs WHERE worktree_path=?", (tree["path"],)).fetchall()
    assert [r[0] for r in scopes] == ["delegate:" + first["taskId"]] * 2
    assert (await execute("worktree_cleanup", next_task, owner)).ok
    assert not (await execute("send_to_agent", {**task, "message": "Again"}, owner)).ok
