import asyncio
import json
import os
import sqlite3

import pytest

from app.db.bootstrap import bootstrap_database
from app.sandbox import get_sandbox_for_workspace
from app.sandbox.local import LocalSandbox
from app.sandbox.search import slice_file_lines
from app.tools import registry
from app.tools.types import ToolContext


@pytest.fixture
def workspace(tmp_path):
    return {"mode": "sandbox", "rootPath": str(tmp_path)}


@pytest.fixture
def execute(workspace, monkeypatch):
    monkeypatch.setattr(registry, "get_workspace_for_conversation", lambda _: workspace)
    monkeypatch.setattr(registry, "get_conversation", lambda _: {"fsWriteApprovalMode": "auto"})
    ctx = ToolContext("conv", workspace["rootPath"], "agent", "run", asyncio.Event())

    async def call(name, **args):
        return await registry.tool_registry.execute(name, args, ctx)

    return call


async def test_ranged_read(execute, workspace):
    assert isinstance(get_sandbox_for_workspace(workspace), LocalSandbox)
    assert (await execute("fs_write", path="notes", content="a\r\nb\f\u2028\r\nc\rd\nend")).ok
    full = (await execute("fs_read", path="notes")).value
    assert (full["content"], full["startLine"], full["endLine"], full["totalLines"]) == ("a\nb\f\u2028\nc\nd\nend", 1, 5, 5)
    part = (await execute("fs_read", path="notes", startLine=2, endLine=4)).value
    assert (part["content"], part["startLine"], part["endLine"]) == ("b\f\u2028\nc\nd\n", 2, 4)
    assert slice_file_lines("a\n", 5) == ("", 1, 5, 1)
    assert slice_file_lines("") == ("", 0, 0, 0)
    for args in ({"startLine": True}, {"startLine": 0}, {"startLine": 4, "endLine": 2}):
        assert not (await execute("fs_read", path="notes", **args)).ok


async def test_tree_and_glob(execute, tmp_path):
    for name in ["a.py", "src/b.py", "src/sub/c.py", ".git/c.py", "node_modules/d.py",
                 "__pycache__/e.py", "dist/d.py", "dist/node_modules/e.py", ".agenthub-tmp-z"]:
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.touch()
    flat = (await execute("fs_list")).value
    assert {"name": "node_modules", "isDirectory": True} in flat["entries"]
    deep = (await execute("fs_list", maxDepth=2)).value
    assert {e["name"] for e in deep["entries"]} == {"src", "src/b.py", "src/sub", "a.py"}
    assert not (await execute("fs_list", maxDepth=4)).ok
    assert (await execute("fs_glob", pattern="**/*.py")).value["matches"] == ["a.py", "src/b.py", "src/sub/c.py"]
    assert (await execute("fs_glob", pattern="dist/**/*.py")).value["matches"] == ["dist/d.py"]
    assert (await execute("fs_glob", pattern="**/*.py", path="dist")).value["matches"] == ["dist/d.py"]
    assert (await execute("fs_glob", pattern="**", maxResults=1)).value["truncated"]
    for pattern in ("../**", "/src", r"C:\src\*", ".", "./"):
        assert not (await execute("fs_glob", pattern=pattern)).ok


async def test_grep(execute, tmp_path):
    for name, data in [("a.py", b"a\nTest.*[]()\r\n" + b"x" * 250), ("b.txt", b"TEST"),
                       ("large", b"Test" + bytes(1048576)), ("binary", b"Test\x00")]:
        (tmp_path / name).write_bytes(data)
    result = await execute("fs_grep", pattern="^test", caseSensitive=False, include="*.py")
    assert result.value["matches"] == [{"path": "a.py", "lineNumber": 2, "line": "Test.*[]()"}]
    assert (await execute("fs_grep", pattern=".*[]()", literal=True, path="a.py")).value["count"] == 1
    assert (await execute("fs_grep", pattern="Test")).value["count"] == 1
    result = (await execute("fs_grep", pattern="xxx", maxResults=1)).value
    assert not result["truncated"] and result["count"] == 1
    (tmp_path / "extra.txt").write_text("xxx")
    result = (await execute("fs_grep", pattern="xxx", maxResults=1)).value
    assert result["truncated"] and len(result["matches"][0]["line"]) == 200
    assert not (await execute("fs_grep", pattern="[")).ok
    for name in ("fs_glob", "fs_grep"):
        assert registry.tool_registry.replay_policy(name) == "safe"


@pytest.mark.parametrize(("name", "args", "options"), [
    ("fs_list", {}, {"path": None, "maxDepth": None}),
    ("fs_glob", {"pattern": "*.py"}, {"path": None, "maxResults": None}),
    ("fs_grep", {"pattern": "x"}, {"path": None, "maxResults": None, "include": None,
                                    "literal": None, "caseSensitive": None}),
])
async def test_null_options_use_defaults(execute, tmp_path, name, args, options):
    (tmp_path / "a.py").write_text("x")
    default = await execute(name, **args)
    explicit = await execute(name, **args, **options)
    assert default.ok and explicit.ok, explicit.error
    assert explicit.value == default.value


async def test_grep_include_on_single_file(execute, tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("match")
    result = await execute("fs_grep", pattern="match", path="src/a.py", include="src/*.py")
    assert result.value["matches"] == [{"path": "src/a.py", "lineNumber": 1, "line": "match"}]


def test_search_boundary(tmp_path, workspace):
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private").write_text("needle")
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(outside), str(root / "alias"))
    else:
        (root / "alias").symlink_to(outside, target_is_directory=True)
        (root / "file").symlink_to(outside / "private")
    sandbox = get_sandbox_for_workspace({**workspace, "rootPath": str(root)})
    assert sandbox.glob("**")["matches"] == []
    assert sandbox.grep("needle")["matches"] == []
    with pytest.raises(PermissionError):
        sandbox.grep("needle", "alias")


def test_builtin_upgrade():
    with sqlite3.connect(":memory:") as conn:
        bootstrap_database(conn)
        agent = conn.execute("SELECT id FROM agents WHERE is_builtin=1 LIMIT 1").fetchone()[0]
        conn.execute("UPDATE agents SET tool_names=? WHERE id=?", ('["fs_read"]', agent))
        for _ in range(2):
            bootstrap_database(conn)
            tools = conn.execute("SELECT tool_names FROM agents WHERE id=?", (agent,)).fetchone()[0]
            assert json.loads(tools) == ["fs_read", "fs_glob", "fs_grep"]


def test_listing_cap_and_paging_after_character_limit(tmp_path, workspace):
    sandbox = get_sandbox_for_workspace(workspace)
    sandbox.write_file("page.txt", "x" * 50001 + "\nlast")
    assert sandbox.read_file("page.txt")["truncated"]
    page = sandbox.read_file("page.txt", start_line=2)
    assert page["content"] == "last" and not page["truncated"]
    for index in range(500):
        (tmp_path / str(index)).touch()
    listing = sandbox.list_dir(max_depth=2)
    assert listing["truncated"] and len(listing["entries"]) == 500
    assert len(sandbox.list_dir()["entries"]) == 501
