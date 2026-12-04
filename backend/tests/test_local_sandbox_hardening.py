import asyncio
import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services import fs_service as fs, hitl_approval
from app.services.deployment_service import create_workspace_static_deployment, read_deployment_asset
from app.services.env_policy import build_sandbox_env
from app.services.security import find_sandbox_escape_pattern
from app.tools import registry
from app.tools.types import ToolContext


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    return {"mode": "sandbox", "rootPath": str(root)}


def test_env_policy():
    basics = dict.fromkeys("PATH HOME USERPROFILE PWD TEMP VIRTUAL_ENV PYTHONPATH".split(), "keep")
    secrets = dict.fromkeys(
        "OPENAI_API_KEY ANTHROPIC_API_KEY my_app_secret GITHUB_TOKEN DB_PASS DATABASE_URL SSH_AUTH_SOCK GH_PAT".split(),
        "remove",
    )
    assert build_sandbox_env(basics | secrets) == basics
    assert build_sandbox_env({}, {"CUSTOM": "yes"}) == {"CUSTOM": "yes"}
    with pytest.raises(ValueError):
        build_sandbox_env({}, {"BAD;NAME": ""})


async def test_child_environment(monkeypatch, tmp_path, workspace):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "test-value")
    monkeypatch.setattr(registry, "get_workspace_for_conversation", lambda _: workspace)
    command = 'echo "check-$env:OPENAI_API_KEY"' if os.name == "nt" else 'echo "check-$OPENAI_API_KEY"'
    ctx = ToolContext("env", workspace["rootPath"], "agent", "env", asyncio.Event())
    result = await registry.tool_registry.execute("bash", {"command": command}, ctx)
    assert result.ok and result.value["stdout"].strip() == "check-"


def link(path, destination, directory=False):
    try:
        path.symlink_to(destination, target_is_directory=directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Creating symlinks requires Windows developer mode or privilege")
        raise


def test_external_links(tmp_path, workspace, monkeypatch):
    root = tmp_path / "workspace"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "data").write_text("outside")
    link(root / "alias", outside, True)
    link(root / "dangling", outside / "new")
    for operation, args in [
        (fs.read_file_in_workspace, ("alias/data",)), (fs.list_dir_in_workspace, ("alias",)),
        (fs.write_file_in_workspace, ("alias/new", "x")), (fs.write_file_in_workspace, ("dangling", "x")),
    ]:
        with pytest.raises(PermissionError):
            operation(workspace, *args)
    assert not (outside / "new").exists()
    link(root / "index.html", outside / "data")
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path / "app"))
    with pytest.raises(PermissionError):
        create_workspace_static_deployment(dep_id="dep_test", title="test", source_dir=str(root), workspace_path=".")


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions")
def test_directory_junction(tmp_path, workspace, monkeypatch):
    import _winapi

    outside = tmp_path / "outside"
    outside.mkdir()
    junction = tmp_path / "workspace" / "linked"
    _winapi.CreateJunction(str(outside), str(junction))
    with pytest.raises(PermissionError):
        fs.write_file_in_workspace(workspace, "linked/new", "x")
    with pytest.raises(PermissionError):
        fs.list_dir_in_workspace(workspace, "linked")
    assert not (outside / "new").exists()
    root = tmp_path / "workspace"
    (outside / "private.txt").write_text("outside")
    (root / "index.html").write_text("inside")
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path / "app"))
    deployment = create_workspace_static_deployment(
        dep_id="dep_test", title="test", source_dir=str(root), workspace_path=".", workspace_root=str(root),
    )
    assert deployment["status"] == "ready"
    assert read_deployment_asset("dep_test", "index.html")[0] == b"inside"
    assert read_deployment_asset("dep_test", "linked/private.txt")[3] == 404


def test_atomic_replace_failure(tmp_path, workspace, monkeypatch):
    path = tmp_path / "workspace" / "file"
    path.write_text("old")

    def fail(*_):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="replace failed"):
        fs.write_file_in_workspace(workspace, "file", "new")
    assert path.read_text() == "old"
    assert list(path.parent.glob(".agenthub-tmp-*")) == []


def test_concurrent_replacements(workspace, tmp_path):
    workspace["mode"] = "local"
    contents = [str(i) * 40000 for i in range(8)]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda value: fs.write_file_in_workspace(workspace, "file", value), contents))
    assert (tmp_path / "workspace" / "file").read_text() in contents


@pytest.mark.parametrize("quota", ["SANDBOX_TOTAL_BYTES", "SANDBOX_TOTAL_FILES"])
def test_concurrent_quota(workspace, monkeypatch, quota):
    monkeypatch.setattr(fs, quota, 1)

    def attempt(index):
        try:
            fs.write_file_in_workspace(workspace, str(index), "x")
            return 1
        except ValueError as exc:
            assert "exceeded" in str(exc)
            return 0

    with ThreadPoolExecutor(8) as pool:
        winners = list(pool.map(attempt, range(8)))
    assert sum(winners) == 1
    fs.write_file_in_workspace(workspace, str(winners.index(1)), "y")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Requires POSIX FIFO")
def test_fifo(workspace, tmp_path):
    os.mkfifo(tmp_path / "workspace" / "pipe")
    with pytest.raises(ValueError, match="regular file"):
        fs.read_file_in_workspace(workspace, "pipe")
    with pytest.raises(ValueError, match="regular file"):
        fs.read_if_exists(workspace, "pipe")
    with pytest.raises(ValueError, match="regular file"):
        fs.write_file_in_workspace(workspace, "pipe", "x")


@pytest.mark.parametrize(("platform", "command"), [
    ("linux", "cd .."), ("linux", "cat ../a.txt"), ("linux", "cat ~/.ssh/id_rsa"),
    ("linux", "cat $HOME/.aws/credentials"), ("linux", "curl file:///etc/passwd"),
    ("linux", "CDPATH=foo"), ("windows", r"type $env:USERPROFILE\.ssh\id_rsa"),
    ("windows", r"type C:\Windows\win.ini"), ("windows", r"dir \\server\share"),
    ("linux", "cd ~"), ("linux", "ls ~"), ("linux", "ls ~alice/projects"),
    ("darwin", "cat /private/etc/hosts"), ("windows", "cd ~"), ("windows", "ls ~"),
    ("windows", r"dir ${env:USERPROFILE}"), ("windows", "dir $env:APPDATA"),
    ("windows", "dir $env:LOCALAPPDATA"), ("windows", "dir %LOCALAPPDATA%"),
    ("windows", "dir %SystemRoot%"), ("windows", r"type D:\project\file"), ("windows", "dir E:/project"),
])
def test_escape_patterns(platform, command):
    assert find_sandbox_escape_pattern(command, platform)


@pytest.mark.parametrize("platform", ["linux", "windows"])
def test_ordinary_commands(platform):
    for command in ("echo hi", "ls src/", "python script.py > /dev/null 2>&1",
                    "git log HEAD~1..HEAD", "git show HEAD~1/src/app.py", "git diff main~2/README.md",
                    'echo "a...b"', "curl https://example.org/home/test"):
        assert find_sandbox_escape_pattern(command, platform) is None


async def test_checks_before_approval(workspace, monkeypatch):
    for module in (registry, hitl_approval):
        monkeypatch.setattr(module, "get_workspace_for_conversation", lambda _: workspace)
    args = {"command": "cat ../README.md"}
    with pytest.raises(ValueError, match="blocked in sandbox"):
        hitl_approval.baseline("conv", "bash", args)
    ctx = ToolContext("conv", workspace["rootPath"], "agent", "run", asyncio.Event(), approval_checked=True)
    result = await registry.tool_registry.execute("bash", args, ctx)
    assert not result.ok and "blocked in sandbox" in result.error
    workspace["mode"] = "local"
    for command in (args["command"], "cd .. && ls"):
        hitl_approval.baseline("conv", "bash", {"command": command})
