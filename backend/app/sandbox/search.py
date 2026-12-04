import fnmatch
import os
import re
from pathlib import Path
from typing import Any, Iterator

from app.services.workspace_utils import assert_path_within_workspace, get_effective_cwd, is_path_within

REPO_IGNORE_PATTERNS = (
    ".git", ".svn", ".hg", "node_modules", "__pycache__", ".venv", "venv", ".tox", ".nox",
    ".eggs", "*.egg-info", "site-packages", "dist", "build", ".next", ".nuxt", ".output",
    ".turbo", "target", "out", ".idea", ".vscode", "*.swp", "*.swo", "*~", ".DS_Store",
    "Thumbs.db", "desktop.ini", ".coverage", "coverage", ".nyc_output", "htmlcov",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".agenthub-tmp-*",
)
_EXACT = frozenset(os.path.normcase(p) for p in REPO_IGNORE_PATTERNS if "*" not in p)
_GLOBS = re.compile("|".join(fnmatch.translate(os.path.normcase(p)) for p in REPO_IGNORE_PATTERNS if "*" in p))
MAX_GREP_FILE_BYTES = 1_048_576


def count_file_lines(content: str) -> int:
    return content.count("\n") + int(bool(content) and not content.endswith("\n"))


def slice_file_lines(content: str, start_line: int | None = None,
                     end_line: int | None = None) -> tuple[str, int, int, int]:
    for name, value in (("startLine", start_line), ("endLine", end_line)):
        if value is not None and (type(value) is not int or value < 1):
            raise ValueError(f"{name} must be >= 1")
    if start_line and end_line and end_line < start_line:
        raise ValueError("endLine must be >= startLine")
    total = count_file_lines(content)
    if not total:
        return "", 0, 0, 0
    start, end = start_line or 1, min(end_line or total, total)
    if start > end:
        return "", total, start, end
    if start == 1 and end == total:
        return content, total, start, end
    lines = content.split("\n")
    last_newline = "\n" if end < len(lines) else ""
    return "\n".join(lines[start - 1:end]) + last_newline, total, start, end


def _glob_parts(pattern: str) -> tuple[str, ...]:
    if not isinstance(pattern, str) or not pattern.strip():
        raise ValueError("pattern must be a non-empty string")
    pattern = pattern.strip().replace("\\", "/")
    parts = tuple(part for part in pattern.split("/") if part not in ("", "."))
    if not parts or pattern.startswith("/") or re.match(r"^[A-Za-z]:", pattern) or ".." in parts:
        raise ValueError("pattern must be a relative glob inside the workspace")
    return parts


def _matches(parts: tuple[str, ...], relative: str) -> bool:
    # Each position is the next path component to consume. ** may consume zero or more.
    names = relative.split("/")
    positions = {0}
    for part in parts:
        if not positions:
            break
        if part == "**":
            positions = set(range(min(positions), len(names) + 1))
        else:
            positions = {i + 1 for i in positions if i < len(names) and fnmatch.fnmatchcase(names[i], part)}
    return len(names) in positions


def walk_entries(workspace: dict[str, Any], path: str, *, explicit: tuple[str, ...] = (),
                 max_depth: int | None = None, hide_dot: bool = False) -> Iterator[tuple[str, str, bool]]:
    root = os.path.realpath(get_effective_cwd(workspace))
    start = assert_path_within_workspace(workspace, path)
    if not os.path.isdir(start):
        if os.path.isfile(start) and not os.path.basename(start).startswith(".agenthub-tmp-"):
            yield os.path.basename(start), start, False
        return
    explicit_prefixes = [explicit[:i + 1] for i, part in enumerate(explicit)
                         if not any(char in part for char in "*?[")]
    stack = [("", start, True)]
    visited = set()
    while stack:
        rel, resolved, directory = stack.pop()
        if rel:
            yield rel, resolved, directory
        if not directory or (max_depth and rel and rel.count("/") + 1 >= max_depth):
            continue
        key = os.path.normcase(resolved)
        if key in visited:
            continue
        visited.add(key)
        children = []
        try:
            entries = os.scandir(resolved)
        except (FileNotFoundError, PermissionError):
            if not rel:
                raise
            continue
        with entries:
            for entry in entries:
                name = entry.name
                sub = f"{rel}/{name}" if rel else name
                normalized = os.path.normcase(name)
                if name.startswith(".agenthub-tmp-") or (hide_dot and name.startswith(".")):
                    continue
                ignored = normalized in _EXACT or _GLOBS.fullmatch(normalized)
                if ignored and not any(_matches(prefix, sub) for prefix in explicit_prefixes):
                    continue
                real = os.path.realpath(entry.path)
                if not is_path_within(real, root):
                    continue
                is_dir = entry.is_dir()
                if is_dir and os.path.normcase(real) != os.path.normcase(entry.path):
                    continue
                if is_dir or entry.is_file():
                    children.append((sub, real, is_dir))
        stack.extend(sorted(children, key=lambda item: item[0] + ("/" if item[2] else ""), reverse=True))


def _limit(value: int, maximum: int) -> int:
    if type(value) is not int:
        raise ValueError("maxResults must be an integer")
    return min(max(value, 1), maximum)


def _iter_workspace_files(workspace, path, explicit=()):
    if not isinstance(path, str):
        raise ValueError("path must be a string")
    base = assert_path_within_workspace(workspace, path)
    if not os.path.exists(base):
        raise FileNotFoundError(f"Search path not found: {path}")
    cwd = os.path.abspath(get_effective_cwd(workspace))
    base_rel = os.path.relpath(os.path.abspath(os.path.join(cwd, path)), cwd)
    if any(part.startswith(".agenthub-tmp-") for part in Path(base_rel).parts):
        return
    is_directory = os.path.isdir(base)
    for relative, real, directory in walk_entries(workspace, path, explicit=explicit):
        if not directory:
            logical = Path(base_rel, relative) if is_directory else Path(base_rel)
            yield relative if is_directory else logical.name, logical.as_posix(), real


def glob_in_workspace(workspace, pattern, path="", *, max_results=200):
    parts = _glob_parts(pattern)
    limit = _limit(max_results, 1000)
    matches = []
    truncated = False
    for relative, logical, _ in _iter_workspace_files(workspace, path, parts):
        if _matches(parts, relative):
            if len(matches) == limit:
                truncated = True
                break
            matches.append(logical)
    return {"pattern": pattern.strip(), "path": path, "matches": matches, "count": len(matches), "truncated": truncated}


def grep_in_workspace(workspace, pattern, path="", *, include=None, literal=False, case_sensitive=True, max_results=100):
    from app.services.fs_service import open_regular_file

    if not isinstance(pattern, str) or not pattern:
        raise ValueError("pattern must be a non-empty string")
    if type(literal) is not bool or type(case_sensitive) is not bool:
        raise ValueError("literal and caseSensitive must be boolean")
    parts = _glob_parts(include) if include is not None else ()
    try:
        regex = re.compile(re.escape(pattern) if literal else pattern, 0 if case_sensitive else re.I)
    except re.error as exc:
        raise ValueError(f"Invalid regex pattern: {exc}") from exc
    limit = _limit(max_results, 500)
    matches = []
    truncated = False
    for relative, logical, _ in _iter_workspace_files(workspace, path, parts):
        if parts:
            candidate = relative.rsplit("/", 1)[-1] if len(parts) == 1 else relative
            if not _matches(parts, candidate) and not _matches(parts, logical):
                continue
        try:
            resolved = assert_path_within_workspace(workspace, logical)
            with open_regular_file(resolved, logical) as (stream, size):
                if size > MAX_GREP_FILE_BYTES:
                    continue
                head = stream.read(8192)
                if not head or b"\x00" in head:
                    continue
                data = head + stream.read(MAX_GREP_FILE_BYTES + 1 - len(head))
        except (OSError, ValueError):
            continue
        if len(data) > MAX_GREP_FILE_BYTES:
            continue
        lines = data.decode("utf-8", errors="replace").removesuffix("\n").split("\n")
        for number, line in enumerate(lines, 1):
            line = line.removesuffix("\r")
            if regex.search(line):
                if len(matches) == limit:
                    truncated = True
                    break
                matches.append({"path": logical, "lineNumber": number, "line": line[:197] + "..." if len(line) > 200 else line})
        if truncated:
            break
    return {"pattern": pattern, "path": path, "matches": matches, "count": len(matches), "truncated": truncated}
