"""Managed SOUL.md and MEMORY.md storage with strict path isolation and crash recovery."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import threading
import time
import weakref
from contextlib import suppress
from pathlib import Path
from typing import Any, Callable, Literal
from uuid import uuid4

from app.config import get_bots_root
from app.services.platform import IS_WINDOWS
from app.services.workspace_utils import is_path_within

FileKind = Literal["soul", "memory"]

SOUL_MAX_CHARS = 4000
MEMORY_MAX_BYTES = 32 * 1024
FILE_NAMES: dict[FileKind, str] = {"soul": "SOUL.md", "memory": "MEMORY.md"}
BOT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
FILE_ATTRIBUTE_REPARSE_POINT = 0x0400

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("OpenAI / Anthropic API Key", re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("GitHub Token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack Token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("Private Key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("Bearer Token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{20,}\b", re.IGNORECASE)),
    (
        "Credential Assignment",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|password|passwd|private[_-]?key)\s*[:=]\s*['\"]?[A-Za-z0-9._+/=-]{12,}['\"]?"
        ),
    ),
)

_BOT_LOCKS: weakref.WeakValueDictionary[str, threading.RLock] = weakref.WeakValueDictionary()
_BOT_LOCKS_GUARD = threading.Lock()


class BotFileSecurityError(ValueError):
    """Raised when a managed bot path fails containment, symlink, or file-type checks."""


class BotFileFormatError(ValueError):
    """Raised when managed bot file content violates encoding, size, or secret rules."""


class BotRevisionConflictError(ValueError):
    """Raised when expectedRevision does not match the current persisted revision."""

    def __init__(self, message: str, *, current_revision: int, current_content: str | None = None):
        super().__init__(message)
        self.current_revision = current_revision
        self.current_content = current_content


class BotFileRecoveryConflictError(RuntimeError):
    """Raised when crash recovery encounters unrecognized third-party disk content."""


def get_bot_lock(bot_id: str) -> threading.RLock:
    with _BOT_LOCKS_GUARD:
        lock = _BOT_LOCKS.get(bot_id)
        if lock is None:
            lock = _BOT_LOCKS[bot_id] = threading.RLock()
        return lock


def validate_bot_id(bot_id: str) -> str:
    if not isinstance(bot_id, str) or not BOT_ID_PATTERN.match(bot_id):
        raise BotFileSecurityError("非法的 Bot 标识，仅允许字母、数字、下划线和连字符")
    if bot_id.upper() in WINDOWS_RESERVED_NAMES:
        raise BotFileSecurityError("非法的 Bot 标识")
    return bot_id


def validate_file_kind(kind: str) -> FileKind:
    if kind not in FILE_NAMES:
        raise BotFileSecurityError(f"不支持的受管文件类型: {kind}")
    return kind  # type: ignore[return-value]


def _is_link_or_reparse(st: os.stat_result) -> bool:
    if stat.S_ISLNK(st.st_mode):
        return True
    if IS_WINDOWS and (getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
        return True
    return False


def _assert_no_link_or_reparse(path: Path) -> os.stat_result | None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise BotFileSecurityError(f"无法检查受管路径状态: {path.name}") from exc
    if _is_link_or_reparse(st):
        raise BotFileSecurityError(f"受管路径不允许符号链接或重解析点: {path.name}")
    return st


def _resolve_bot_dir(bot_id: str, *, create: bool = False) -> tuple[Path, Path]:
    safe_id = validate_bot_id(bot_id)
    root = get_bots_root()
    if create:
        root.mkdir(parents=True, exist_ok=True)
    root_st = _assert_no_link_or_reparse(root)
    if root_st is not None and not stat.S_ISDIR(root_st.st_mode):
        raise BotFileSecurityError("Bots 受管根目录不是目录")
    real_root = Path(os.path.realpath(str(root)))
    bot_dir = root / safe_id
    if bot_dir.parent != root:
        raise BotFileSecurityError("Bot 目录路径越界")
    if create and not bot_dir.exists():
        # Double-check not a dangling symlink before mkdir
        _assert_no_link_or_reparse(bot_dir)
        bot_dir.mkdir(mode=0o700, exist_ok=True)
    dir_st = _assert_no_link_or_reparse(bot_dir)
    if dir_st is not None and not stat.S_ISDIR(dir_st.st_mode):
        raise BotFileSecurityError("Bot 受管目录不是常规目录")
    if dir_st is not None:
        real_dir = Path(os.path.realpath(str(bot_dir)))
        if not is_path_within(str(real_dir), str(real_root)) or real_dir == real_root:
            raise BotFileSecurityError("Bot 受管目录解析超出受管根目录")
    return root, bot_dir


def resolve_managed_file_path(bot_id: str, kind: FileKind, *, create_dir: bool = False) -> Path:
    file_kind = validate_file_kind(kind)
    root, bot_dir = _resolve_bot_dir(bot_id, create=create_dir)
    target = bot_dir / FILE_NAMES[file_kind]
    if target.parent != bot_dir or target.name != FILE_NAMES[file_kind]:
        raise BotFileSecurityError("受管文件路径异常")
    st = _assert_no_link_or_reparse(target)
    if st is not None:
        if not stat.S_ISREG(st.st_mode):
            raise BotFileSecurityError(f"受管文件 {target.name} 不是常规文件")
        real_root = os.path.realpath(str(root))
        real_dir = os.path.realpath(str(bot_dir))
        real_target = os.path.realpath(str(target))
        if not is_path_within(real_target, real_dir) or not is_path_within(real_target, real_root):
            raise BotFileSecurityError(f"受管文件 {target.name} 指向受管目录之外")
    return target


def normalize_content(text: str) -> str:
    if not isinstance(text, str):
        raise BotFileFormatError("文件内容必须为文本")
    if "\x00" in text:
        raise BotFileFormatError("文件内容包含非法空字节")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def content_hash(text: str) -> str:
    return hashlib.sha256(normalize_content(text).encode("utf-8")).hexdigest()


def detect_suspected_secret(text: str) -> str | None:
    for label, pattern in _SECRET_PATTERNS:
        if pattern.search(text):
            return label
    return None


def validate_content(kind: FileKind, text: str, *, check_secrets: bool = False) -> str:
    normalized = normalize_content(text)
    encoded = normalized.encode("utf-8")
    if kind == "soul":
        if len(normalized) > SOUL_MAX_CHARS:
            raise BotFileFormatError(f"身份与职责正文不能超过 {SOUL_MAX_CHARS} 个字符")
    else:
        if len(encoded) > MEMORY_MAX_BYTES:
            raise BotFileFormatError(f"长期记忆文件不能超过 {MEMORY_MAX_BYTES // 1024} KiB")
        if check_secrets:
            if hit := detect_suspected_secret(normalized):
                raise BotFileFormatError(f"检测到疑似凭据或密钥（{hit}），禁止保存到长期记忆")
    return normalized


def read_managed_file(bot_id: str, kind: FileKind) -> tuple[str, str]:
    target = resolve_managed_file_path(bot_id, kind, create_dir=False)
    st = _assert_no_link_or_reparse(target)
    if st is None:
        raise FileNotFoundError(f"受管文件缺失: {FILE_NAMES[kind]}")
    if not stat.S_ISREG(st.st_mode):
        raise BotFileSecurityError(f"受管文件 {target.name} 不是常规文件")
    max_raw = (MEMORY_MAX_BYTES * 2 if kind == "memory" else SOUL_MAX_CHARS * 6) + 1024
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(target), flags)
    except OSError as exc:
        if IS_WINDOWS:
            _assert_no_link_or_reparse(target)
        raise BotFileSecurityError(f"无法安全打开受管文件 {target.name}") from exc
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise BotFileSecurityError(f"受管文件 {target.name} 不是常规文件")
        raw = stream.read(max_raw + 1)
    if len(raw) > max_raw:
        raise BotFileFormatError(f"受管文件 {target.name} 超出大小限制")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BotFileFormatError(f"受管文件 {target.name} 不是合法的 UTF-8 编码") from exc
    normalized = validate_content(kind, text, check_secrets=False)
    return normalized, content_hash(normalized)


def _write_temp_file(bot_dir: Path, kind: FileKind, normalized: str) -> Path:
    tmp_name = f".tmp-{kind}-{uuid4().hex}"
    tmp_path = bot_dir / tmp_name
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(str(tmp_path), flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(normalized.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp_path)
        raise
    return tmp_path


def seed_bot_files(bot_id: str, soul_content: str = "", memory_content: str = "") -> tuple[str, str]:
    """Create missing SOUL.md / MEMORY.md without overwriting existing user files."""
    with get_bot_lock(bot_id):
        _, bot_dir = _resolve_bot_dir(bot_id, create=True)
        hashes: dict[FileKind, str] = {}
        for kind, initial in (("soul", soul_content), ("memory", memory_content)):
            target = resolve_managed_file_path(bot_id, kind, create_dir=True)
            if _assert_no_link_or_reparse(target) is None:
                normalized = validate_content(kind, initial, check_secrets=False)
                tmp = _write_temp_file(bot_dir, kind, normalized)
                try:
                    os.replace(tmp, target)
                except BaseException:
                    with suppress(OSError):
                        os.unlink(tmp)
                    raise
                hashes[kind] = content_hash(normalized)
            else:
                _, existing_hash = read_managed_file(bot_id, kind)
                hashes[kind] = existing_hash
        return hashes["soul"], hashes["memory"]


def _parse_pending_op(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def recover_pending_file_op(conn: sqlite3.Connection, bot_id: str) -> dict[str, Any] | None:
    """Resolve an incomplete pending file commit on disk against DB state."""
    with get_bot_lock(bot_id):
        row = conn.execute(
            "SELECT id, revision, soul_hash, memory_hash, pending_file_op_json, state FROM bots WHERE id = ?",
            (bot_id,),
        ).fetchone()
        if not row:
            return None
        op = _parse_pending_op(row["pending_file_op_json"])
        if not op:
            return None
        kind = validate_file_kind(str(op.get("kind") or ""))
        old_hash = str(op.get("oldHash") or "")
        new_hash = str(op.get("newHash") or "")
        target_rev = int(op.get("targetRevision") or (row["revision"] + 1))
        tmp_name = str(op.get("tmpName") or "")
        _, bot_dir = _resolve_bot_dir(bot_id, create=False)
        if tmp_name and "/" not in tmp_name and "\\" not in tmp_name and ".." not in tmp_name:
            with suppress(OSError):
                os.unlink(bot_dir / tmp_name)
        _, disk_hash = read_managed_file(bot_id, kind)
        now = int(time.time() * 1000)
        hash_col = "soul_hash" if kind == "soul" else "memory_hash"
        if disk_hash == new_hash:
            conn.execute(
                f"UPDATE bots SET revision = ?, {hash_col} = ?, pending_file_op_json = NULL, updated_at = ? WHERE id = ?",
                (target_rev, new_hash, now, bot_id),
            )
            conn.commit()
            return {"botId": bot_id, "outcome": "committed", "revision": target_rev}
        if disk_hash == old_hash:
            conn.execute(
                "UPDATE bots SET pending_file_op_json = NULL, updated_at = ? WHERE id = ?",
                (now, bot_id),
            )
            conn.commit()
            return {"botId": bot_id, "outcome": "rolled_back", "revision": row["revision"]}
        # Third distinct content on disk: preserve file and surface recovery conflict.
        raise BotFileRecoveryConflictError(
            f"Bot {bot_id} 的 {FILE_NAMES[kind]} 在恢复时检测到未知外部修改，已保留磁盘内容，请核对后再保存"
        )


def recover_all_pending_file_ops(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT id FROM bots WHERE pending_file_op_json IS NOT NULL").fetchall()
    results: list[dict[str, Any]] = []
    for row in rows:
        bot_id = row["id"]
        try:
            res = recover_pending_file_op(conn, bot_id)
            if res:
                results.append(res)
        except Exception as exc:
            results.append({"botId": bot_id, "outcome": "conflict", "error": str(exc)})
    return results


def sync_external_edit_if_needed(conn: sqlite3.Connection, bot_id: str, kind: FileKind) -> tuple[int, str, str]:
    """Read file and bump revision if a valid external edit changed the disk hash."""
    with get_bot_lock(bot_id):
        recover_pending_file_op(conn, bot_id)
        row = conn.execute(
            "SELECT revision, soul_hash, memory_hash FROM bots WHERE id = ?",
            (bot_id,),
        ).fetchone()
        if not row:
            raise LookupError(f"Bot 不存在: {bot_id}")
        content, disk_hash = read_managed_file(bot_id, kind)
        hash_col = "soul_hash" if kind == "soul" else "memory_hash"
        stored_hash = row[hash_col] or ""
        revision = int(row["revision"])
        if disk_hash != stored_hash:
            revision += 1
            conn.execute(
                f"UPDATE bots SET revision = ?, {hash_col} = ?, updated_at = ? WHERE id = ?",
                (revision, disk_hash, int(time.time() * 1000), bot_id),
            )
            conn.commit()
            if kind == "memory":
                from app.services.bot_identity import evict_stale_memory_contexts
                evict_stale_memory_contexts(bot_id, disk_hash)
        return revision, content, disk_hash


def commit_managed_file(
    conn: sqlite3.Connection,
    bot_id: str,
    kind: FileKind,
    content: str,
    expected_revision: int,
    *,
    check_secrets: bool = False,
    before_replace_hook: Callable[[], None] | None = None,
    after_replace_hook: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Atomically commit SOUL.md or MEMORY.md with optimistic concurrency and crash recovery."""
    file_kind = validate_file_kind(kind)
    normalized = validate_content(file_kind, content, check_secrets=check_secrets)
    new_hash = content_hash(normalized)

    with get_bot_lock(bot_id):
        try:
            current_revision, current_content, old_hash = sync_external_edit_if_needed(conn, bot_id, file_kind)
        except FileNotFoundError:
            row = conn.execute("SELECT revision FROM bots WHERE id = ?", (bot_id,)).fetchone()
            if not row:
                raise LookupError(f"Bot 不存在: {bot_id}")
            current_revision, current_content, old_hash = int(row["revision"]), "", ""
        if expected_revision != current_revision:
            raise BotRevisionConflictError(
                f"版本冲突：当前版本为 {current_revision}，请先刷新后再保存",
                current_revision=current_revision,
                current_content=current_content,
            )

        target_revision = current_revision + 1
        _, bot_dir = _resolve_bot_dir(bot_id, create=True)
        target = resolve_managed_file_path(bot_id, file_kind, create_dir=True)
        tmp_path = _write_temp_file(bot_dir, file_kind, normalized)
        pending_op = {
            "kind": file_kind,
            "oldHash": old_hash,
            "newHash": new_hash,
            "targetRevision": target_revision,
            "tmpName": tmp_path.name,
        }
        now = int(time.time() * 1000)
        hash_col = "soul_hash" if file_kind == "soul" else "memory_hash"
        try:
            conn.execute(
                "UPDATE bots SET pending_file_op_json = ?, updated_at = ? WHERE id = ? AND revision = ?",
                (json.dumps(pending_op, ensure_ascii=False), now, bot_id, current_revision),
            )
            conn.commit()
            if before_replace_hook:
                before_replace_hook()
            os.replace(tmp_path, target)
            if after_replace_hook:
                after_replace_hook()
            conn.execute(
                f"UPDATE bots SET revision = ?, {hash_col} = ?, pending_file_op_json = NULL, updated_at = ? WHERE id = ?",
                (target_revision, new_hash, int(time.time() * 1000), bot_id),
            )
            conn.commit()
            if file_kind == "memory":
                from app.services.bot_identity import evict_stale_memory_contexts
                evict_stale_memory_contexts(bot_id, new_hash)
        except BaseException:
            if tmp_path.exists():
                with suppress(OSError):
                    os.unlink(tmp_path)
            raise

        return {
            "botId": bot_id,
            "kind": file_kind,
            "content": normalized,
            "hash": new_hash,
            "revision": target_revision,
        }


def parse_memory_entries(content: str) -> list[str]:
    """Return non-empty memory lines in file order."""
    normalized = normalize_content(content)
    entries: list[str] = []
    for raw_line in normalized.split("\n"):
        stripped = raw_line.strip()
        if not stripped:
            continue
        entries.append(stripped)
    return entries


def format_memory_entries(entries: list[str]) -> str:
    cleaned = [line.strip() for line in entries if line and line.strip()]
    if not cleaned:
        return ""
    formatted = [line if line.startswith("- ") else f"- {line}" for line in cleaned]
    return "\n".join(formatted) + "\n"
