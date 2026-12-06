from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from app.services.skill_parser import compute_dir_hash, validate_slug
from app.services.skill_targets import SkillTarget

IS_WINDOWS = sys.platform == "win32"


class SkillConflictError(Exception):
    def __init__(self, message: str, *, code: str = "conflict", target_path: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.target_path = target_path


def norm_real_path(path: Path) -> str:
    return os.path.normcase(os.path.realpath(str(path)))


def is_junction(path: Path) -> bool:
    if hasattr(path, "is_junction"):
        try:
            return path.is_junction()
        except OSError:
            return False
    return False


def is_link_or_junction(path: Path) -> bool:
    try:
        return path.is_symlink() or is_junction(path)
    except OSError:
        return False


def path_exists_or_link(path: Path) -> bool:
    return path.exists() or is_link_or_junction(path)


def remove_link_safely(dst: Path) -> None:
    """Remove only the symlink or Windows junction itself without touching source files."""
    if is_junction(dst):
        os.rmdir(dst)
    elif dst.is_symlink():
        os.unlink(dst)
    else:
        raise ValueError(f"Refusing to unlink non-link path: {dst}")


def _resolve_direct_child(target_skills_dir: Path, slug: str) -> Path:
    valid_slug = validate_slug(slug)
    parent = target_skills_dir.resolve()
    dst = parent / valid_slug
    if dst.parent != parent:
        raise ValueError(f"Target path escapes skillsDir: {slug}")
    return dst


def _create_windows_junction(src: Path, dst: Path) -> bool:
    if not IS_WINDOWS:
        return False
    try:
        import _winapi  # type: ignore[import-not-found]

        if hasattr(_winapi, "CreateJunction"):
            _winapi.CreateJunction(str(src), str(dst))
            return True
    except OSError:
        return False
    except Exception:
        pass
    try:
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(dst), str(src)],
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
        )
        return res.returncode == 0
    except OSError:
        return False


def deploy_skill(
    skill_dir: Path,
    slug: str,
    content_hash: str,
    target: SkillTarget,
    *,
    force: bool = False,
) -> dict[str, Any]:
    if target.kind == "agenthub_builtin" or not target.skillsDir:
        return {
            "syncMode": "runtime",
            "targetPath": None,
            "syncedHash": content_hash,
            "syncStatus": "synced",
            "lastError": None,
        }

    src = skill_dir.resolve()
    if not src.is_dir():
        raise FileNotFoundError(f"SSOT skill directory missing: {src}")

    skills_root = Path(target.skillsDir)
    skills_root.mkdir(parents=True, exist_ok=True)
    dst = _resolve_direct_child(skills_root, slug)

    if path_exists_or_link(dst):
        if is_link_or_junction(dst):
            if norm_real_path(dst) == norm_real_path(src):
                mode = "junction" if is_junction(dst) else "symlink"
                return {
                    "syncMode": mode,
                    "targetPath": str(dst),
                    "syncedHash": content_hash,
                    "syncStatus": "synced",
                    "lastError": None,
                }
            if not force:
                raise SkillConflictError(
                    f"目标位置已存在指向外部目录的链接：{dst}",
                    code="external_link_exists",
                    target_path=str(dst),
                )
            remove_link_safely(dst)
        else:
            if not force:
                raise SkillConflictError(
                    f"目标位置已存在未纳管的实体目录：{dst}。请先导入或确认覆盖。",
                    code="unmanaged_dir_exists",
                    target_path=str(dst),
                )
            if dst.is_dir():
                shutil.rmtree(dst)
            else:
                dst.unlink()

    if IS_WINDOWS:
        if _create_windows_junction(src, dst):
            return {
                "syncMode": "junction",
                "targetPath": str(dst),
                "syncedHash": content_hash,
                "syncStatus": "synced",
                "lastError": None,
            }
        try:
            os.symlink(str(src), str(dst), target_is_directory=True)
            return {
                "syncMode": "symlink",
                "targetPath": str(dst),
                "syncedHash": content_hash,
                "syncStatus": "synced",
                "lastError": None,
            }
        except OSError:
            shutil.copytree(src, dst)
            return {
                "syncMode": "copy",
                "targetPath": str(dst),
                "syncedHash": content_hash,
                "syncStatus": "synced",
                "lastError": None,
            }

    try:
        os.symlink(str(src), str(dst), target_is_directory=True)
        return {
            "syncMode": "symlink",
            "targetPath": str(dst),
            "syncedHash": content_hash,
            "syncStatus": "synced",
            "lastError": None,
        }
    except OSError:
        shutil.copytree(src, dst)
        return {
            "syncMode": "copy",
            "targetPath": str(dst),
            "syncedHash": content_hash,
            "syncStatus": "synced",
            "lastError": None,
        }


def undeploy_skill(
    slug: str,
    target: SkillTarget,
    *,
    sync_mode: str | None = None,
    synced_hash: str | None = None,
    force: bool = False,
) -> None:
    if target.kind == "agenthub_builtin" or not target.skillsDir:
        return

    skills_root = Path(target.skillsDir)
    if not skills_root.exists():
        return
    dst = _resolve_direct_child(skills_root, slug)
    if not path_exists_or_link(dst):
        return

    if is_link_or_junction(dst):
        remove_link_safely(dst)
        return

    if sync_mode == "copy" or not is_link_or_junction(dst):
        if dst.is_dir():
            if not force and synced_hash:
                current_hash = compute_dir_hash(dst)
                if current_hash != synced_hash:
                    raise SkillConflictError(
                        f"目标目录已被外部修改，取消勾选将丢弃本地改动：{dst}",
                        code="copy_drifted",
                        target_path=str(dst),
                    )
            shutil.rmtree(dst)
        else:
            dst.unlink()


def resync_copy_deployment(
    skill_dir: Path,
    slug: str,
    content_hash: str,
    target: SkillTarget,
) -> dict[str, Any]:
    if target.kind == "agenthub_builtin" or not target.skillsDir:
        return {
            "syncMode": "runtime",
            "targetPath": None,
            "syncedHash": content_hash,
            "syncStatus": "synced",
            "lastError": None,
        }
    skills_root = Path(target.skillsDir)
    skills_root.mkdir(parents=True, exist_ok=True)
    dst = _resolve_direct_child(skills_root, slug)
    if path_exists_or_link(dst):
        if is_link_or_junction(dst):
            remove_link_safely(dst)
        elif dst.is_dir():
            shutil.rmtree(dst)
        else:
            dst.unlink()
    shutil.copytree(skill_dir.resolve(), dst)
    return {
        "syncMode": "copy",
        "targetPath": str(dst),
        "syncedHash": content_hash,
        "syncStatus": "synced",
        "lastError": None,
    }


def verify_and_repair_deployment(
    skill_dir: Path,
    slug: str,
    content_hash: str,
    target: SkillTarget,
    sync_mode: str,
) -> dict[str, Any]:
    if target.kind == "agenthub_builtin" or not target.skillsDir:
        return {
            "syncMode": "runtime",
            "targetPath": None,
            "syncedHash": content_hash,
            "syncStatus": "synced",
            "lastError": None,
        }
    skills_root = Path(target.skillsDir)
    dst = _resolve_direct_child(skills_root, slug)
    if is_link_or_junction(dst) and norm_real_path(dst) == norm_real_path(skill_dir):
        mode = "junction" if is_junction(dst) else "symlink"
        return {
            "syncMode": mode,
            "targetPath": str(dst),
            "syncedHash": content_hash,
            "syncStatus": "synced",
            "lastError": None,
        }
    if sync_mode == "copy" and dst.is_dir() and not is_link_or_junction(dst):
        if compute_dir_hash(dst) == content_hash:
            return {
                "syncMode": "copy",
                "targetPath": str(dst),
                "syncedHash": content_hash,
                "syncStatus": "synced",
                "lastError": None,
            }
        return resync_copy_deployment(skill_dir, slug, content_hash, target)
    return deploy_skill(skill_dir, slug, content_hash, target, force=False)
