from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from app.db.client import db_read, db_tx
from app.ids import new_skill_id
from app.services.skill_parser import (
    compute_dir_hash,
    count_skill_files,
    find_skill_md,
    get_ssot_root,
    list_skill_files,
    parse_skill_dir,
    parse_skill_md,
    resolve_ssot_skill_dir,
    slugify,
    validate_slug,
)
from app.services.skill_sync import (
    IS_WINDOWS,
    SkillConflictError,
    deploy_skill,
    is_link_or_junction,
    norm_real_path,
    remove_link_safely,
    resync_copy_deployment,
    undeploy_skill,
    verify_and_repair_deployment,
)
from app.services.skill_targets import SkillTarget, get_target, list_targets


def _now_ms() -> int:
    return int(time.time() * 1000)


def _path_hash(raw_path: Path) -> str:
    return hashlib.sha256(norm_real_path(raw_path).encode("utf-8")).hexdigest()


def _is_within_ssot(path: Path) -> bool:
    ssot_norm = norm_real_path(get_ssot_root())
    real_norm = norm_real_path(path)
    return real_norm == ssot_norm or real_norm.startswith(ssot_norm + os.sep)


def _normalize_skill_md_filename(skill_dir: Path) -> Path:
    upper = skill_dir / "SKILL.md"
    lower = skill_dir / "skill.md"
    if upper.is_file():
        return upper
    if lower.is_file():
        if IS_WINDOWS:
            tmp = skill_dir / "_SKILL_TMP.md"
            lower.rename(tmp)
            tmp.rename(upper)
        else:
            lower.rename(upper)
        return upper
    raise ValueError(f"SKILL.md not found in {skill_dir}")


def _row_to_skill(
    row: sqlite3.Row,
    deployments: dict[str, dict[str, Any]],
    repo_names: dict[str, str],
) -> dict[str, Any]:
    commit_sha = row["commit_sha"]
    remote_sha = row["remote_sha"]
    has_update = bool(commit_sha and remote_sha and commit_sha != remote_sha)
    repo_id = row["repo_id"]
    return {
        "id": row["id"],
        "slug": row["slug"],
        "name": row["name"],
        "description": row["description"],
        "sourceType": row["source_type"],
        "repoId": repo_id,
        "repoName": repo_names.get(repo_id) if repo_id else None,
        "repoUrl": row["repo_url"],
        "repoSubpath": row["repo_subpath"],
        "branch": row["branch"],
        "commitSha": commit_sha,
        "remoteSha": remote_sha,
        "hasUpdate": has_update,
        "contentHash": row["content_hash"],
        "deployments": deployments,
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def list_skills_overview() -> dict[str, Any]:
    ssot_dir = get_ssot_root()
    with db_read() as conn:
        skill_rows = conn.execute("SELECT * FROM skills ORDER BY updated_at DESC, slug ASC").fetchall()
        dep_rows = conn.execute("SELECT * FROM skill_deployments").fetchall()
        repo_rows = conn.execute("SELECT id, name FROM skill_repos").fetchall()

    repo_names = {row["id"]: row["name"] for row in repo_rows}
    deps_by_skill: dict[str, dict[str, dict[str, Any]]] = {}
    enabled_counts: dict[str, int] = {}

    for dep in dep_rows:
        sid = dep["skill_id"]
        tid = dep["target_id"]
        enabled = bool(dep["enabled"])
        if enabled:
            enabled_counts[tid] = enabled_counts.get(tid, 0) + 1
        deps_by_skill.setdefault(sid, {})[tid] = {
            "enabled": enabled,
            "syncMode": dep["sync_mode"],
            "targetPath": dep["target_path"],
            "syncedHash": dep["synced_hash"],
            "syncStatus": dep["sync_status"],
            "lastError": dep["last_error"],
            "updatedAt": dep["updated_at"],
        }

    targets = list_targets(enabled_counts)
    skills = [
        _row_to_skill(row, deps_by_skill.get(row["id"], {}), repo_names)
        for row in skill_rows
    ]
    unmanaged = scan_unmanaged()
    return {
        "ssotDir": str(ssot_dir),
        "targets": [t.model_dump(exclude={"compatReadDirs"}) for t in targets],
        "skills": skills,
        "unmanagedCount": len(unmanaged),
    }


def get_skill_detail(skill_id: str) -> dict[str, Any]:
    with db_read() as conn:
        row = conn.execute("SELECT * FROM skills WHERE id = ?", (skill_id,)).fetchone()
        if not row:
            raise LookupError(f"Skill not found: {skill_id}")
        dep_rows = conn.execute(
            "SELECT * FROM skill_deployments WHERE skill_id = ?", (skill_id,)
        ).fetchall()
        repo_names = {
            r["id"]: r["name"]
            for r in conn.execute("SELECT id, name FROM skill_repos").fetchall()
        }

    deployments = {
        dep["target_id"]: {
            "enabled": bool(dep["enabled"]),
            "syncMode": dep["sync_mode"],
            "targetPath": dep["target_path"],
            "syncedHash": dep["synced_hash"],
            "syncStatus": dep["sync_status"],
            "lastError": dep["last_error"],
            "updatedAt": dep["updated_at"],
        }
        for dep in dep_rows
    }
    skill_dir = resolve_ssot_skill_dir(row["slug"])
    skill_md = find_skill_md(skill_dir)
    content = skill_md.read_text(encoding="utf-8", errors="replace") if skill_md else ""
    files = list_skill_files(skill_dir) if skill_dir.is_dir() else []

    detail = _row_to_skill(row, deployments, repo_names)
    detail["content"] = content
    detail["files"] = files
    detail["ssotPath"] = str(skill_dir)
    return detail


def create_local_skill(
    *,
    slug: str,
    name: str | None = None,
    description: str = "",
    content: str | None = None,
    target_ids: list[str] | None = None,
) -> dict[str, Any]:
    valid_slug = validate_slug(slug)
    skill_dir = resolve_ssot_skill_dir(valid_slug)

    with db_read() as conn:
        if conn.execute("SELECT 1 FROM skills WHERE slug = ?", (valid_slug,)).fetchone():
            raise SkillConflictError(f"Skill slug already exists: {valid_slug}", code="slug_exists")

    if skill_dir.exists():
        raise SkillConflictError(
            f"SSOT directory already exists for slug: {valid_slug}", code="slug_exists"
        )

    display_name = (name or "").strip() or valid_slug
    if content is None or not content.strip():
        desc_line = description.strip() or "Describe when and how to use this skill."
        content = (
            f"---\n"
            f"name: {display_name}\n"
            f"description: {desc_line}\n"
            f"---\n\n"
            f"# {display_name}\n\n"
            f"{desc_line}\n"
        )

    skill_dir.mkdir(parents=True, exist_ok=False)
    try:
        (skill_dir / "SKILL.md").write_text(content, encoding="utf-8")
        parsed_name, parsed_desc = parse_skill_md(content, valid_slug)
        content_hash = compute_dir_hash(skill_dir)
        skill_id = new_skill_id()
        now = _now_ms()
        with db_tx() as conn:
            conn.execute(
                """INSERT INTO skills (
                    id, slug, name, description, source_type, content_hash, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'local', ?, ?, ?)""",
                (skill_id, valid_slug, parsed_name, parsed_desc, content_hash, now, now),
            )
    except Exception:
        shutil.rmtree(skill_dir, ignore_errors=True)
        raise

    for tid in target_ids or []:
        try:
            toggle_skill_target(skill_id, tid, enabled=True, force=False)
        except Exception:
            pass

    return get_skill_detail(skill_id)


def import_local_dir(
    *,
    source_dir: str,
    slug: str | None = None,
    target_ids: list[str] | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    src = Path(source_dir).expanduser().resolve()
    if not src.is_dir():
        raise ValueError(f"Source directory does not exist: {source_dir}")
    if not find_skill_md(src):
        raise ValueError(f"SKILL.md not found in source directory: {source_dir}")

    valid_slug = validate_slug(slug) if slug else slugify(src.name)
    skill_dir = resolve_ssot_skill_dir(valid_slug)

    if norm_real_path(src) == norm_real_path(skill_dir):
        raise ValueError("Source directory is already inside AgentHub SSOT")

    existing_id: str | None = None
    with db_read() as conn:
        existing = conn.execute("SELECT id FROM skills WHERE slug = ?", (valid_slug,)).fetchone()
        if existing:
            if not overwrite:
                raise SkillConflictError(
                    f"Skill slug already exists: {valid_slug}", code="slug_exists"
                )
            existing_id = existing["id"]

    if skill_dir.exists():
        if not overwrite:
            raise SkillConflictError(
                f"SSOT directory already exists: {valid_slug}", code="slug_exists"
            )
        shutil.rmtree(skill_dir)

    shutil.copytree(src, skill_dir, ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules"))
    _normalize_skill_md_filename(skill_dir)
    parsed_name, parsed_desc = parse_skill_dir(skill_dir, valid_slug)
    content_hash = compute_dir_hash(skill_dir)
    now = _now_ms()

    if existing_id:
        skill_id = existing_id
        with db_tx() as conn:
            conn.execute(
                """UPDATE skills SET name = ?, description = ?, content_hash = ?, updated_at = ?
                   WHERE id = ?""",
                (parsed_name, parsed_desc, content_hash, now, skill_id),
            )
        _resync_enabled_deployments(skill_id, valid_slug, skill_dir, content_hash)
    else:
        skill_id = new_skill_id()
        with db_tx() as conn:
            conn.execute(
                """INSERT INTO skills (
                    id, slug, name, description, source_type, content_hash, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'imported', ?, ?, ?)""",
                (skill_id, valid_slug, parsed_name, parsed_desc, content_hash, now, now),
            )

    for tid in target_ids or []:
        try:
            toggle_skill_target(skill_id, tid, enabled=True, force=False)
        except Exception:
            pass

    return get_skill_detail(skill_id)


def update_skill_content(skill_id: str, content: str) -> dict[str, Any]:
    with db_read() as conn:
        row = conn.execute("SELECT * FROM skills WHERE id = ?", (skill_id,)).fetchone()
        if not row:
            raise LookupError(f"Skill not found: {skill_id}")

    slug = row["slug"]
    skill_dir = resolve_ssot_skill_dir(slug)
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text(content, encoding="utf-8")

    parsed_name, parsed_desc = parse_skill_md(content, slug)
    content_hash = compute_dir_hash(skill_dir)
    now = _now_ms()

    with db_tx() as conn:
        conn.execute(
            """UPDATE skills SET name = ?, description = ?, content_hash = ?, updated_at = ?
               WHERE id = ?""",
            (parsed_name, parsed_desc, content_hash, now, skill_id),
        )

    _resync_enabled_deployments(skill_id, slug, skill_dir, content_hash)
    return get_skill_detail(skill_id)


def _resync_enabled_deployments(
    skill_id: str, slug: str, skill_dir: Path, content_hash: str
) -> None:
    with db_read() as conn:
        deps = conn.execute(
            "SELECT * FROM skill_deployments WHERE skill_id = ? AND enabled = 1",
            (skill_id,),
        ).fetchall()

    now = _now_ms()
    for dep in deps:
        tid = dep["target_id"]
        target = get_target(tid)
        if not target:
            continue
        if dep["sync_mode"] == "copy":
            try:
                res = resync_copy_deployment(skill_dir, slug, content_hash, target)
                with db_tx() as conn:
                    conn.execute(
                        """UPDATE skill_deployments
                           SET synced_hash = ?, sync_status = ?, last_error = NULL, updated_at = ?
                           WHERE skill_id = ? AND target_id = ?""",
                        (res["syncedHash"], res["syncStatus"], now, skill_id, tid),
                    )
            except Exception as exc:
                with db_tx() as conn:
                    conn.execute(
                        """UPDATE skill_deployments
                           SET sync_status = 'error', last_error = ?, updated_at = ?
                           WHERE skill_id = ? AND target_id = ?""",
                        (str(exc), now, skill_id, tid),
                    )
        else:
            with db_tx() as conn:
                conn.execute(
                    """UPDATE skill_deployments
                       SET synced_hash = ?, sync_status = 'synced', last_error = NULL, updated_at = ?
                       WHERE skill_id = ? AND target_id = ?""",
                    (content_hash, now, skill_id, tid),
                )


def toggle_skill_target(
    skill_id: str,
    target_id: str,
    *,
    enabled: bool,
    force: bool = False,
) -> dict[str, Any]:
    target = get_target(target_id)
    if not target:
        raise LookupError(f"Unknown skill target: {target_id}")

    with db_read() as conn:
        row = conn.execute("SELECT * FROM skills WHERE id = ?", (skill_id,)).fetchone()
        if not row:
            raise LookupError(f"Skill not found: {skill_id}")
        dep = conn.execute(
            "SELECT * FROM skill_deployments WHERE skill_id = ? AND target_id = ?",
            (skill_id, target_id),
        ).fetchone()

    slug = row["slug"]
    skill_dir = resolve_ssot_skill_dir(slug)
    content_hash = row["content_hash"]
    now = _now_ms()

    if enabled:
        res = deploy_skill(skill_dir, slug, content_hash, target, force=force)
        with db_tx() as conn:
            conn.execute(
                """INSERT INTO skill_deployments (
                    skill_id, target_id, enabled, sync_mode, target_path, synced_hash, sync_status, last_error, updated_at
                ) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(skill_id, target_id) DO UPDATE SET
                    enabled = 1,
                    sync_mode = excluded.sync_mode,
                    target_path = excluded.target_path,
                    synced_hash = excluded.synced_hash,
                    sync_status = excluded.sync_status,
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at""",
                (
                    skill_id,
                    target_id,
                    res["syncMode"],
                    res["targetPath"],
                    res["syncedHash"],
                    res["syncStatus"],
                    res["lastError"],
                    now,
                ),
            )
        return {
            "skillId": skill_id,
            "targetId": target_id,
            "enabled": True,
            **res,
            "updatedAt": now,
        }

    undeploy_skill(
        slug,
        target,
        sync_mode=dep["sync_mode"] if dep else None,
        synced_hash=dep["synced_hash"] if dep else None,
        force=force,
    )
    with db_tx() as conn:
        conn.execute(
            """INSERT INTO skill_deployments (
                skill_id, target_id, enabled, sync_mode, target_path, synced_hash, sync_status, last_error, updated_at
            ) VALUES (?, ?, 0, ?, ?, NULL, 'synced', NULL, ?)
            ON CONFLICT(skill_id, target_id) DO UPDATE SET
                enabled = 0,
                sync_status = 'synced',
                last_error = NULL,
                updated_at = excluded.updated_at""",
            (
                skill_id,
                target_id,
                dep["sync_mode"] if dep else ("runtime" if target.kind in ("agent", "agenthub_builtin") else "junction"),
                dep["target_path"] if dep else None,
                now,
            ),
        )
    return {
        "skillId": skill_id,
        "targetId": target_id,
        "enabled": False,
        "syncMode": dep["sync_mode"] if dep else "junction",
        "targetPath": dep["target_path"] if dep else None,
        "syncedHash": None,
        "syncStatus": "synced",
        "lastError": None,
        "updatedAt": now,
    }


def batch_toggle_target(
    *,
    skill_ids: list[str],
    target_id: str,
    enabled: bool,
    force: bool = False,
) -> dict[str, Any]:
    succeeded: list[str] = []
    errors: list[dict[str, str]] = []
    for sid in skill_ids:
        try:
            toggle_skill_target(sid, target_id, enabled=enabled, force=force)
            succeeded.append(sid)
        except Exception as exc:
            errors.append({"skillId": sid, "error": str(exc)})
    return {"succeeded": succeeded, "errors": errors}


def delete_skill(skill_id: str, *, force: bool = False) -> None:
    with db_read() as conn:
        row = conn.execute("SELECT * FROM skills WHERE id = ?", (skill_id,)).fetchone()
        if not row:
            raise LookupError(f"Skill not found: {skill_id}")
        deps = conn.execute(
            "SELECT * FROM skill_deployments WHERE skill_id = ? AND enabled = 1",
            (skill_id,),
        ).fetchall()

    slug = row["slug"]
    for dep in deps:
        target = get_target(dep["target_id"])
        if target:
            undeploy_skill(
                slug,
                target,
                sync_mode=dep["sync_mode"],
                synced_hash=dep["synced_hash"],
                force=force,
            )

    skill_dir = resolve_ssot_skill_dir(slug)
    if skill_dir.exists():
        shutil.rmtree(skill_dir)

    with db_tx() as conn:
        conn.execute("DELETE FROM skills WHERE id = ?", (skill_id,))


def sync_all_deployments() -> dict[str, Any]:
    with db_read() as conn:
        rows = conn.execute(
            """SELECT d.*, s.slug, s.content_hash
               FROM skill_deployments d
               JOIN skills s ON s.id = d.skill_id
               WHERE d.enabled = 1"""
        ).fetchall()

    repaired = 0
    errors: list[dict[str, str]] = []
    now = _now_ms()

    for row in rows:
        target = get_target(row["target_id"])
        if not target:
            continue
        skill_dir = resolve_ssot_skill_dir(row["slug"])
        try:
            res = verify_and_repair_deployment(
                skill_dir, row["slug"], row["content_hash"], target, row["sync_mode"]
            )
            with db_tx() as conn:
                conn.execute(
                    """UPDATE skill_deployments
                       SET sync_mode = ?, target_path = ?, synced_hash = ?, sync_status = ?, last_error = NULL, updated_at = ?
                       WHERE skill_id = ? AND target_id = ?""",
                    (
                        res["syncMode"],
                        res["targetPath"],
                        res["syncedHash"],
                        res["syncStatus"],
                        now,
                        row["skill_id"],
                        row["target_id"],
                    ),
                )
            repaired += 1
        except Exception as exc:
            with db_tx() as conn:
                conn.execute(
                    """UPDATE skill_deployments
                       SET sync_status = 'error', last_error = ?, updated_at = ?
                       WHERE skill_id = ? AND target_id = ?""",
                    (str(exc), now, row["skill_id"], row["target_id"]),
                )
            errors.append(
                {
                    "skillId": row["skill_id"],
                    "targetId": row["target_id"],
                    "error": str(exc),
                }
            )

    return {"checked": len(rows), "repaired": repaired, "errors": errors}


def scan_unmanaged() -> list[dict[str, Any]]:
    with db_read() as conn:
        existing_slugs = {
            row["slug"] for row in conn.execute("SELECT slug FROM skills").fetchall()
        }
        ignored = {
            (row["target_id"], row["path_hash"])
            for row in conn.execute("SELECT target_id, path_hash FROM skill_ignored_paths").fetchall()
        }

    targets = list_targets()
    found: list[dict[str, Any]] = []
    seen_real_per_target: set[tuple[str, str]] = set()

    for target in targets:
        if not target.skillsDir:
            continue
        scan_dirs: list[Path] = [Path(target.skillsDir)]
        for compat in target.compatReadDirs:
            p = Path(compat)
            if norm_real_path(p) != norm_real_path(Path(target.skillsDir)):
                scan_dirs.append(p)

        for root_dir in scan_dirs:
            if not root_dir.is_dir():
                continue
            try:
                children = sorted(root_dir.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue

            for entry in children:
                if entry.name.startswith("."):
                    continue
                if not entry.is_dir():
                    continue
                if _is_within_ssot(entry):
                    continue
                p_hash = _path_hash(entry)
                if (target.id, p_hash) in ignored:
                    continue
                dedupe_key = (target.id, norm_real_path(entry))
                if dedupe_key in seen_real_per_target:
                    continue
                if not find_skill_md(entry):
                    continue

                seen_real_per_target.add(dedupe_key)
                candidate_slug = slugify(entry.name)
                try:
                    name, description = parse_skill_dir(entry, candidate_slug)
                except Exception:
                    name, description = candidate_slug, ""

                found.append(
                    {
                        "targetId": target.id,
                        "targetName": target.name,
                        "slug": candidate_slug,
                        "dirName": entry.name,
                        "name": name,
                        "description": description,
                        "rawPath": str(entry),
                        "pathHash": p_hash,
                        "fileCount": count_skill_files(entry),
                        "isLink": is_link_or_junction(entry),
                        "conflict": candidate_slug in existing_slugs,
                    }
                )

    return found


def _next_available_slug(base_slug: str, existing_slugs: set[str]) -> str:
    if base_slug not in existing_slugs and not resolve_ssot_skill_dir(base_slug).exists():
        return base_slug
    idx = 2
    while True:
        suffix = f"-{idx}"
        candidate = f"{base_slug[: 64 - len(suffix)]}{suffix}"
        if candidate not in existing_slugs and not resolve_ssot_skill_dir(candidate).exists():
            return candidate
        idx += 1


def import_unmanaged(
    items: list[dict[str, Any]],
    *,
    mode: str = "move_and_link",
    on_conflict: str = "rename",
) -> dict[str, Any]:
    imported: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []

    with db_read() as conn:
        existing_slugs = {
            row["slug"] for row in conn.execute("SELECT slug FROM skills").fetchall()
        }

    for item in items:
        raw_path = Path(str(item.get("rawPath") or "")).expanduser()
        target_id = str(item.get("targetId") or "")
        requested_slug = item.get("slug")
        try:
            if not raw_path.is_dir():
                raise ValueError(f"Directory not found: {raw_path}")
            if not find_skill_md(raw_path):
                raise ValueError(f"SKILL.md not found in {raw_path}")

            base_slug = validate_slug(requested_slug) if requested_slug else slugify(raw_path.name)
            overwrite = False
            if base_slug in existing_slugs or resolve_ssot_skill_dir(base_slug).exists():
                if on_conflict == "skip":
                    skipped.append({"rawPath": str(raw_path), "reason": "slug_exists"})
                    continue
                if on_conflict == "overwrite":
                    overwrite = True
                    final_slug = base_slug
                else:
                    final_slug = _next_available_slug(base_slug, existing_slugs)
            else:
                final_slug = base_slug

            detail = import_local_dir(
                source_dir=str(raw_path),
                slug=final_slug,
                overwrite=overwrite,
            )
            existing_slugs.add(final_slug)

            # Link back to original target if move_and_link and directory is in primary target skillsDir
            target = get_target(target_id) if target_id else None
            if mode == "move_and_link" and target and target.skillsDir:
                expected_dst = Path(target.skillsDir).resolve() / raw_path.name
                same_primary = norm_real_path(raw_path.parent) == norm_real_path(Path(target.skillsDir))
                if same_primary and raw_path.name == final_slug:
                    if is_link_or_junction(raw_path):
                        remove_link_safely(raw_path)
                    elif raw_path.is_dir():
                        shutil.rmtree(raw_path)
                    toggle_skill_target(detail["id"], target_id, enabled=True, force=True)
                elif not expected_dst.exists() and not is_link_or_junction(expected_dst):
                    toggle_skill_target(detail["id"], target_id, enabled=True, force=False)

            imported.append(detail)
        except Exception as exc:
            errors.append({"rawPath": str(raw_path), "error": str(exc)})

    return {"imported": imported, "skipped": skipped, "errors": errors}


def ignore_unmanaged(items: list[dict[str, str]]) -> int:
    now = _now_ms()
    count = 0
    with db_tx() as conn:
        for item in items:
            target_id = str(item.get("targetId") or "").strip()
            raw_path_str = str(item.get("rawPath") or "").strip()
            if not target_id or not raw_path_str:
                continue
            p_hash = _path_hash(Path(raw_path_str))
            conn.execute(
                """INSERT OR IGNORE INTO skill_ignored_paths (target_id, path_hash, raw_path, ignored_at)
                   VALUES (?, ?, ?, ?)""",
                (target_id, p_hash, raw_path_str, now),
            )
            count += 1
    return count


def open_directory_in_file_manager(target_dir: Path) -> None:
    resolved = target_dir.resolve()
    if not resolved.exists():
        resolved.mkdir(parents=True, exist_ok=True)
    if IS_WINDOWS:
        os.startfile(str(resolved))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(resolved)])
    else:
        subprocess.Popen(["xdg-open", str(resolved)])
