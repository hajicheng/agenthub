from __future__ import annotations

import os
import posixpath
import stat
import tempfile
import threading
import weakref
from contextlib import contextmanager, nullcontext, suppress
from typing import Any

from app.sandbox.search import slice_file_lines, walk_entries
from app.db.client import db_read, row_to_workspace
from app.services.workspace_utils import assert_path_within_workspace, get_effective_cwd, resolve_safe_path

MAX_READ_BYTES = 1_048_576
MAX_READ_CHARS = 50_000
MAX_WRITE_BYTES = 100 * 1024
SANDBOX_TOTAL_BYTES = 100 * 1024 * 1024
SANDBOX_TOTAL_FILES = 1000

_FILE_LOCKS: weakref.WeakValueDictionary = weakref.WeakValueDictionary()
_FILE_LOCKS_GUARD = threading.Lock()


def get_file_lock(real_path: str) -> threading.Lock:
    key = os.path.normcase(real_path)
    with _FILE_LOCKS_GUARD:
        lock = _FILE_LOCKS.get(key)
        if lock is None:
            lock = _FILE_LOCKS[key] = threading.Lock()
        return lock


def get_workspace_for_conversation(conversation_id: str) -> dict[str, Any] | None:
    with db_read() as conn:
        row = conn.execute(
            "SELECT * FROM workspaces WHERE conversation_id = ?", (conversation_id,)
        ).fetchone()
        return row_to_workspace(row) if row else None


class _NotRegularFile(ValueError):
    pass


def workspace_for_worktree(
    workspace: dict | None, conversation_id: str, run_id: str | None, *, cwd: str | None = None,
) -> dict | None:
    if workspace is None or run_id is None:
        return workspace
    if cwd is not None and os.path.normcase(cwd) == os.path.normcase(get_effective_cwd(workspace)):
        return workspace
    with db_read() as conn:
        row = conn.execute(
            """SELECT n.worktree_path FROM workflow_node_runs n
               JOIN workflow_runs r ON r.id=n.workflow_run_id
               WHERE n.agent_run_id=? AND r.conversation_id=?
               UNION ALL SELECT worktree_path FROM agent_runs WHERE id=? AND conversation_id=?""",
            (run_id, conversation_id, run_id, conversation_id),
        ).fetchone()
    if row and row["worktree_path"]:
        path = row["worktree_path"]
        return {**workspace, "rootPath": path, "boundPath": path}
    return workspace


def read_if_exists(workspace: dict[str, Any], target: str) -> str | None:
    abs_path = assert_path_within_workspace(workspace, target)
    try:
        return _read_regular_file(abs_path, target).decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except _NotRegularFile:
        raise
    except (OSError, ValueError):
        return None


@contextmanager
def open_regular_file(abs_path: str, target: str):
    mode = os.stat(abs_path).st_mode
    if stat.S_ISDIR(mode):
        raise _NotRegularFile(f"Not a file: {target}")
    if not stat.S_ISREG(mode):
        raise _NotRegularFile(f"Not a regular file: {target}")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(abs_path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise _NotRegularFile(f"Not a regular file: {target}")
        yield stream, info.st_size


def _read_regular_file(abs_path: str, target: str) -> bytes:
    with open_regular_file(abs_path, target) as (stream, size):
        data = stream.read(MAX_READ_BYTES + 1)
        if len(data) > MAX_READ_BYTES:
            raise ValueError(f"File too large ({size / 1024 / 1024:.2f} MB > 1 MB limit)")
        return data


def read_file_in_workspace(workspace: dict[str, Any], target: str, *,
                           start_line: int | None = None, end_line: int | None = None) -> dict[str, Any]:
    abs_path = assert_path_within_workspace(workspace, target)
    try:
        data = _read_regular_file(abs_path, target)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"File not found: {target}") from exc
    size = len(data)
    raw = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    raw, total, first, last = slice_file_lines(raw, start_line, end_line)
    truncated = len(raw) > MAX_READ_CHARS
    content = (
        raw[:MAX_READ_CHARS] + f"\n\n[TRUNCATED at {MAX_READ_CHARS} chars]"
        if truncated
        else raw
    )
    return {
        "path": target,
        "absolutePath": abs_path,
        "cwd": get_effective_cwd(workspace),
        "size": size,
        "content": content,
        "totalLines": total,
        "startLine": first,
        "endLine": last,
        "truncated": truncated,
    }


def _scan_workspace_usage(root_path: str) -> tuple[int, int]:
    total_bytes = 0
    total_files = 0
    if not os.path.isdir(root_path):
        return 0, 0
    visited: set[str] = set()
    stack = [root_path]
    while stack:
        current = stack.pop()
        try:
            real = os.path.realpath(current)
        except OSError:
            continue
        if real in visited or os.path.normcase(real) != os.path.normcase(current):
            continue
        visited.add(real)
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        try:
                            total_bytes += entry.stat(follow_symlinks=False).st_size
                            total_files += 1
                        except OSError:
                            pass
        except OSError:
            continue
    return total_bytes, total_files


def write_file_in_workspace(workspace: dict[str, Any], target: str, content: str) -> dict[str, Any]:
    data = content.encode("utf-8")
    size = len(data)
    if size > MAX_WRITE_BYTES:
        raise ValueError(f"Content too large ({size / 1024:.1f} KB > 100 KB limit)")
    abs_path = assert_path_within_workspace(workspace, target)

    sandbox = workspace.get("mode") == "sandbox"
    root = os.path.realpath(get_effective_cwd(workspace))
    quota_lock = get_file_lock("quota:" + root) if sandbox else nullcontext()
    with quota_lock, get_file_lock(abs_path):
        try:
            previous = os.stat(abs_path)
        except FileNotFoundError:
            previous = None
        if previous and not stat.S_ISREG(previous.st_mode):
            raise ValueError(f"Not a regular file: {target}")
        if sandbox:
            used_bytes, used_files = _scan_workspace_usage(root)
            if used_bytes + size - (previous.st_size if previous else 0) > SANDBOX_TOTAL_BYTES:
                raise ValueError("Workspace quota exceeded (100 MB cap)")
            if used_files + int(previous is None) > SANDBOX_TOTAL_FILES:
                raise ValueError("Workspace file count exceeded (1000 cap)")

        parent = os.path.dirname(abs_path)
        os.makedirs(parent, exist_ok=True)
        tmp = tempfile.NamedTemporaryFile(dir=parent, prefix=".agenthub-tmp-", delete=False)
        try:
            with tmp:
                tmp.write(data)
                tmp.flush()
            if previous:
                os.chmod(tmp.name, stat.S_IMODE(previous.st_mode))
            os.replace(tmp.name, abs_path)
        except BaseException:
            with suppress(OSError):
                os.unlink(tmp.name)
            raise
    return {
        "path": target,
        "absolutePath": abs_path,
        "cwd": get_effective_cwd(workspace),
        "bytes": size,
    }


def list_dir_in_workspace(workspace: dict[str, Any], target: str = "", *, max_depth: int = 1) -> dict[str, Any]:
    if type(max_depth) is not int or not 1 <= max_depth <= 3:
        raise ValueError("maxDepth must be between 1 and 3")
    rel_path = "" if target == "" else target
    abs_path = assert_path_within_workspace(workspace, target)
    if not os.path.isdir(abs_path):
        raise ValueError(f"Not a directory: {target or '(root)'}")

    entries: list[dict[str, Any]] = []
    truncated = False
    if max_depth > 1:
        for name, resolved, is_dir in walk_entries(workspace, target, max_depth=max_depth, hide_dot=True):
            if len(entries) == 500:
                truncated = True
                break
            item = {"name": name, "isDirectory": is_dir}
            if not is_dir:
                with suppress(OSError):
                    item["size"] = os.stat(resolved).st_size
            entries.append(item)
    else:
        with os.scandir(abs_path) as it:
            for entry in it:
                if entry.name.startswith(".") or resolve_safe_path(workspace, os.path.join(target, entry.name)) is None:
                    continue
                is_dir = entry.is_dir()
                item: dict[str, Any] = {"name": entry.name, "isDirectory": is_dir}
                if not is_dir:
                    try:
                        item["size"] = entry.stat().st_size
                    except OSError:
                        pass
                entries.append(item)

    entries.sort(key=lambda e: (not e["isDirectory"], e["name"].lower()))

    if rel_path == "":
        parent = None
    else:
        p = posixpath.dirname(rel_path.replace("\\", "/"))
        parent = "" if p in (".", "") else p

    return {
        "relPath": rel_path,
        "absolutePath": abs_path,
        "parent": parent,
        "entries": entries,
        **({"truncated": True} if truncated else {}),
    }
