from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.db.client import db_read, db_tx
from app.ids import new_skill_id, new_skill_repo_id
from app.services.skill_parser import (
    compute_dir_hash,
    find_skill_md,
    parse_skill_dir,
    parse_skill_md,
    resolve_ssot_skill_dir,
    slugify,
    validate_slug,
)
from app.services.skill_service import (
    _normalize_skill_md_filename,
    _resync_enabled_deployments,
    get_skill_detail,
    toggle_skill_target,
)
from app.services.skill_sync import SkillConflictError

GITHUB_REPO_RE = re.compile(
    r"^https://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,128}$")
GIT_TIMEOUT_SECONDS = 60


def _now_ms() -> int:
    return int(time.time() * 1000)


def validate_git_url(url: str) -> str:
    cleaned = url.strip()
    if not cleaned or cleaned.startswith("-"):
        raise ValueError("Invalid repository URL")
    parsed = urlsplit(cleaned)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Only https:// Git repository URLs without embedded credentials are allowed")
    return cleaned.rstrip("/")


def validate_branch(branch: str) -> str:
    cleaned = branch.strip() or "main"
    if cleaned.startswith("-") or ".." in cleaned or not BRANCH_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid branch name: {branch}")
    return cleaned


def validate_subpath(subpath: str) -> str:
    cleaned = subpath.strip().strip("/").replace("\\", "/")
    if not cleaned:
        return ""
    parts = cleaned.split("/")
    if any(part in ("", ".", "..") or part.startswith("-") for part in parts):
        raise ValueError(f"Invalid repository subpath: {subpath}")
    return "/".join(parts)


def _parse_github_owner_repo(url: str) -> tuple[str, str] | None:
    match = GITHUB_REPO_RE.match(url)
    if not match:
        return None
    return match.group("owner"), match.group("repo")


def _run_git(args: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT_SECONDS,
        shell=False,
    )


async def _fetch_github_index(
    owner: str, repo: str, branch: str, skills_root: str
) -> list[dict[str, Any]]:
    tree_url = f"https://api.github.com/repos/{owner}/{repo}/git/trees/{branch}?recursive=1"
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "AgentHub-Skills/1.0"}
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        resp = await client.get(tree_url, headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(f"GitHub tree API returned {resp.status_code}")
        data = resp.json()
        tree = data.get("tree") or []
        prefix = f"{skills_root}/" if skills_root else ""

        skill_md_paths: list[str] = []
        for node in tree:
            if node.get("type") != "blob":
                continue
            path = str(node.get("path") or "")
            if prefix and not path.startswith(prefix):
                continue
            fname = path.rsplit("/", 1)[-1]
            if fname in ("SKILL.md", "skill.md"):
                skill_md_paths.append(path)

        entries: list[dict[str, Any]] = []
        for md_path in skill_md_paths[:80]:
            subpath = md_path.rsplit("/", 1)[0] if "/" in md_path else ""
            raw_slug = subpath.rsplit("/", 1)[-1] if subpath else repo
            slug = slugify(raw_slug)
            raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{md_path}"
            name, description = slug, ""
            try:
                md_resp = await client.get(raw_url, headers={"User-Agent": "AgentHub-Skills/1.0"})
                if md_resp.status_code == 200:
                    name, description = parse_skill_md(md_resp.text, slug)
            except Exception:
                pass
            entries.append(
                {
                    "slug": slug,
                    "name": name,
                    "description": description,
                    "subpath": subpath,
                }
            )
        return entries


def _fetch_git_sparse_index(
    repo_url: str, branch: str, skills_root: str
) -> list[dict[str, Any]]:
    with tempfile.TemporaryDirectory(prefix="agenthub-skill-idx-") as tmp:
        tmp_path = Path(tmp)
        res = _run_git(
            [
                "clone",
                "--depth=1",
                "--branch",
                branch,
                "--single-branch",
                "--",
                repo_url,
                str(tmp_path / "repo"),
            ]
        )
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip() or "git clone failed")
        repo_dir = tmp_path / "repo"
        scan_root = (repo_dir / skills_root).resolve() if skills_root else repo_dir.resolve()
        if not scan_root.is_dir():
            return []

        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        for md_path in sorted(scan_root.rglob("*")):
            if not md_path.is_file() or md_path.name not in ("SKILL.md", "skill.md"):
                continue
            skill_dir = md_path.parent
            rel = skill_dir.relative_to(repo_dir).as_posix()
            subpath = "" if rel == "." else rel
            if subpath in seen:
                continue
            seen.add(subpath)
            raw_slug = skill_dir.name if subpath else repo_url.rsplit("/", 1)[-1]
            slug = slugify(raw_slug)
            try:
                name, description = parse_skill_dir(skill_dir, slug)
            except Exception:
                name, description = slug, ""
            entries.append(
                {
                    "slug": slug,
                    "name": name,
                    "description": description,
                    "subpath": subpath,
                }
            )
        return entries


async def fetch_repo_index(
    repo_url: str, branch: str, skills_root: str
) -> list[dict[str, Any]]:
    gh = _parse_github_owner_repo(repo_url)
    if gh:
        try:
            return await _fetch_github_index(gh[0], gh[1], branch, skills_root)
        except Exception:
            pass
    return _fetch_git_sparse_index(repo_url, branch, skills_root)


def _row_to_repo(row: sqlite3.Row) -> dict[str, Any]:
    try:
        cached = json.loads(row["cached_index_json"] or "[]")
    except Exception:
        cached = []
    return {
        "id": row["id"],
        "name": row["name"],
        "repoUrl": row["repo_url"],
        "branch": row["branch"],
        "skillsRoot": row["skills_root"],
        "enabled": bool(row["enabled"]),
        "skillCount": len(cached) if isinstance(cached, list) else 0,
        "lastFetchedAt": row["last_fetched_at"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def list_repos() -> list[dict[str, Any]]:
    with db_read() as conn:
        rows = conn.execute("SELECT * FROM skill_repos ORDER BY created_at DESC").fetchall()
    return [_row_to_repo(r) for r in rows]


async def add_repo(
    *,
    repo_url: str,
    name: str | None = None,
    branch: str = "main",
    skills_root: str = "",
) -> dict[str, Any]:
    valid_url = validate_git_url(repo_url)
    valid_branch = validate_branch(branch)
    valid_root = validate_subpath(skills_root)
    gh = _parse_github_owner_repo(valid_url)
    display_name = (name or "").strip() or (f"{gh[0]}/{gh[1]}" if gh else valid_url.rsplit("/", 1)[-1])

    entries = await fetch_repo_index(valid_url, valid_branch, valid_root)
    now = _now_ms()
    repo_id = new_skill_repo_id()
    with db_tx() as conn:
        existing = conn.execute("SELECT id FROM skill_repos WHERE repo_url = ?", (valid_url,)).fetchone()
        if existing:
            raise SkillConflictError(f"Repository already exists: {valid_url}", code="repo_exists")
        conn.execute(
            """INSERT INTO skill_repos (
                id, name, repo_url, branch, skills_root, enabled, cached_index_json, last_fetched_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?)""",
            (
                repo_id,
                display_name,
                valid_url,
                valid_branch,
                valid_root,
                json.dumps(entries, ensure_ascii=False),
                now,
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM skill_repos WHERE id = ?", (repo_id,)).fetchone()
    return _row_to_repo(row)


def delete_repo(repo_id: str) -> None:
    with db_tx() as conn:
        deleted = conn.execute("DELETE FROM skill_repos WHERE id = ?", (repo_id,)).rowcount
        if not deleted:
            raise LookupError(f"Skill repository not found: {repo_id}")


async def list_discover_skills(*, refresh: bool = False) -> list[dict[str, Any]]:
    with db_read() as conn:
        repos = conn.execute("SELECT * FROM skill_repos WHERE enabled = 1 ORDER BY created_at DESC").fetchall()
        installed_rows = conn.execute("SELECT id, slug, repo_url, repo_subpath FROM skills").fetchall()

    installed_by_slug = {r["slug"]: r["id"] for r in installed_rows}
    installed_by_source = {
        (r["repo_url"], r["repo_subpath"] or ""): r["id"]
        for r in installed_rows
        if r["repo_url"]
    }

    items: list[dict[str, Any]] = []
    for repo in repos:
        cached_raw = repo["cached_index_json"]
        entries: list[dict[str, Any]] = []
        if refresh or not cached_raw:
            try:
                entries = await fetch_repo_index(
                    repo["repo_url"], repo["branch"], repo["skills_root"]
                )
                now = _now_ms()
                with db_tx() as conn:
                    conn.execute(
                        "UPDATE skill_repos SET cached_index_json = ?, last_fetched_at = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(entries, ensure_ascii=False), now, now, repo["id"]),
                    )
            except Exception:
                try:
                    entries = json.loads(cached_raw or "[]")
                except Exception:
                    entries = []
        else:
            try:
                entries = json.loads(cached_raw)
            except Exception:
                entries = []

        for entry in entries:
            slug = str(entry.get("slug") or "")
            subpath = str(entry.get("subpath") or "")
            installed_id = installed_by_source.get((repo["repo_url"], subpath)) or installed_by_slug.get(slug)
            items.append(
                {
                    "repoId": repo["id"],
                    "repoName": repo["name"],
                    "repoUrl": repo["repo_url"],
                    "branch": repo["branch"],
                    "subpath": subpath,
                    "slug": slug,
                    "name": entry.get("name") or slug,
                    "description": entry.get("description") or "",
                    "installed": bool(installed_id),
                    "installedSkillId": installed_id,
                }
            )
    return items


def _clone_skill_subpath(
    repo_url: str, branch: str, subpath: str, target_tmp: Path
) -> tuple[Path, str]:
    repo_dir = target_tmp / "repo"
    clone_args = ["clone", "--depth=1", "--branch", branch, "--single-branch"]
    if subpath:
        clone_args.extend(["--filter=blob:none", "--sparse"])
    clone_args.extend(["--", repo_url, str(repo_dir)])

    res = _run_git(clone_args)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or "git clone failed")

    if subpath:
        sp = _run_git(["sparse-checkout", "set", "--", subpath], cwd=repo_dir)
        if sp.returncode != 0:
            raise RuntimeError(sp.stderr.strip() or "git sparse-checkout failed")

    sha_res = _run_git(["rev-parse", "HEAD"], cwd=repo_dir)
    commit_sha = sha_res.stdout.strip() if sha_res.returncode == 0 else ""

    src_dir = (repo_dir / subpath).resolve() if subpath else repo_dir.resolve()
    if not str(src_dir).startswith(str(repo_dir.resolve())):
        raise ValueError("Subpath escapes cloned repository root")
    if not src_dir.is_dir() or not find_skill_md(src_dir):
        raise ValueError(f"SKILL.md not found at subpath '{subpath or '.'}'")
    return src_dir, commit_sha


def install_from_git(
    *,
    repo_url: str,
    branch: str = "main",
    subpath: str = "",
    slug: str | None = None,
    repo_id: str | None = None,
    target_ids: list[str] | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    valid_url = validate_git_url(repo_url)
    valid_branch = validate_branch(branch)
    valid_subpath = validate_subpath(subpath)

    with tempfile.TemporaryDirectory(prefix="agenthub-skill-install-") as tmp:
        src_dir, commit_sha = _clone_skill_subpath(
            valid_url, valid_branch, valid_subpath, Path(tmp)
        )
        default_slug = slugify(valid_subpath.rsplit("/", 1)[-1] if valid_subpath else valid_url.rsplit("/", 1)[-1])
        valid_slug = validate_slug(slug) if slug else default_slug
        skill_dir = resolve_ssot_skill_dir(valid_slug)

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

        shutil.copytree(src_dir, skill_dir, ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules"))
        _normalize_skill_md_filename(skill_dir)
        parsed_name, parsed_desc = parse_skill_dir(skill_dir, valid_slug)
        content_hash = compute_dir_hash(skill_dir)
        now = _now_ms()

        if existing_id:
            skill_id = existing_id
            with db_tx() as conn:
                conn.execute(
                    """UPDATE skills
                       SET name = ?, description = ?, source_type = 'git',
                           repo_id = COALESCE(?, repo_id), repo_url = ?, repo_subpath = ?,
                           branch = ?, commit_sha = ?, remote_sha = ?, content_hash = ?, updated_at = ?
                       WHERE id = ?""",
                    (
                        parsed_name,
                        parsed_desc,
                        repo_id,
                        valid_url,
                        valid_subpath or None,
                        valid_branch,
                        commit_sha or None,
                        commit_sha or None,
                        content_hash,
                        now,
                        skill_id,
                    ),
                )
            _resync_enabled_deployments(skill_id, valid_slug, skill_dir, content_hash)
        else:
            skill_id = new_skill_id()
            with db_tx() as conn:
                conn.execute(
                    """INSERT INTO skills (
                        id, slug, name, description, source_type, repo_id, repo_url, repo_subpath,
                        branch, commit_sha, remote_sha, content_hash, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 'git', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        skill_id,
                        valid_slug,
                        parsed_name,
                        parsed_desc,
                        repo_id,
                        valid_url,
                        valid_subpath or None,
                        valid_branch,
                        commit_sha or None,
                        commit_sha or None,
                        content_hash,
                        now,
                        now,
                    ),
                )

    for tid in target_ids or []:
        try:
            toggle_skill_target(skill_id, tid, enabled=True, force=False)
        except Exception:
            pass

    return get_skill_detail(skill_id)


def _ls_remote_head(repo_url: str, branch: str) -> str | None:
    res = _run_git(["ls-remote", "--", repo_url, f"refs/heads/{branch}"])
    if res.returncode != 0 or not res.stdout.strip():
        return None
    first_line = res.stdout.strip().splitlines()[0]
    sha = first_line.split()[0].strip()
    return sha or None


def check_updates() -> dict[str, Any]:
    with db_read() as conn:
        rows = conn.execute(
            "SELECT id, slug, repo_url, branch, commit_sha FROM skills WHERE source_type = 'git' AND repo_url IS NOT NULL"
        ).fetchall()

    grouped: dict[tuple[str, str], list[sqlite3.Row]] = {}
    for row in rows:
        key = (row["repo_url"], row["branch"] or "main")
        grouped.setdefault(key, []).append(row)

    updated_skill_ids: list[str] = []
    errors: list[dict[str, str]] = []
    now = _now_ms()

    for (repo_url, branch), group_rows in grouped.items():
        try:
            valid_url = validate_git_url(repo_url)
            valid_branch = validate_branch(branch)
            remote_sha = _ls_remote_head(valid_url, valid_branch)
            if not remote_sha:
                continue
            with db_tx() as conn:
                for r in group_rows:
                    conn.execute(
                        "UPDATE skills SET remote_sha = ?, updated_at = ? WHERE id = ?",
                        (remote_sha, now, r["id"]),
                    )
                    if r["commit_sha"] and r["commit_sha"] != remote_sha:
                        updated_skill_ids.append(r["id"])
        except Exception as exc:
            errors.append({"repoUrl": repo_url, "error": str(exc)})

    return {
        "checked": len(rows),
        "updatesAvailable": updated_skill_ids,
        "errors": errors,
    }


def update_git_skill(skill_id: str) -> dict[str, Any]:
    with db_read() as conn:
        row = conn.execute("SELECT * FROM skills WHERE id = ?", (skill_id,)).fetchone()
        if not row:
            raise LookupError(f"Skill not found: {skill_id}")
        if row["source_type"] != "git" or not row["repo_url"]:
            raise ValueError("Only git-sourced skills can be updated from remote")

    return install_from_git(
        repo_url=row["repo_url"],
        branch=row["branch"] or "main",
        subpath=row["repo_subpath"] or "",
        slug=row["slug"],
        repo_id=row["repo_id"],
        overwrite=True,
    )
