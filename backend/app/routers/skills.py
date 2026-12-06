from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.skill_parser import get_ssot_root, resolve_ssot_skill_dir
from app.services.skill_repo_service import (
    add_repo,
    check_updates,
    delete_repo,
    install_from_git,
    list_discover_skills,
    list_repos,
    update_git_skill,
)
from app.services.skill_service import (
    batch_toggle_target,
    create_local_skill,
    delete_skill,
    get_skill_detail,
    ignore_unmanaged,
    import_local_dir,
    import_unmanaged,
    list_skills_overview,
    open_directory_in_file_manager,
    scan_unmanaged,
    sync_all_deployments,
    toggle_skill_target,
    update_skill_content,
)
from app.services.skill_sync import SkillConflictError

router = APIRouter(prefix="/api/skills", tags=["skills"])


class CreateSkillBody(BaseModel):
    mode: Literal["create", "import_dir", "install_git"] = "create"
    slug: str | None = None
    name: str | None = None
    description: str = ""
    content: str | None = None
    sourceDir: str | None = None
    repoUrl: str | None = None
    branch: str = "main"
    subpath: str = ""
    repoId: str | None = None
    targetIds: list[str] = Field(default_factory=list)
    overwrite: bool = False


class UpdateSkillBody(BaseModel):
    content: str


class ToggleTargetBody(BaseModel):
    enabled: bool
    force: bool = False


class BatchToggleBody(BaseModel):
    skillIds: list[str] = Field(min_length=1)
    targetId: str
    enabled: bool
    force: bool = False


class UnmanagedItemRef(BaseModel):
    targetId: str
    rawPath: str
    slug: str | None = None


class ImportUnmanagedBody(BaseModel):
    items: list[UnmanagedItemRef] = Field(min_length=1)
    mode: Literal["move_and_link", "copy_only"] = "move_and_link"
    onConflict: Literal["rename", "overwrite", "skip"] = "rename"


class IgnoreUnmanagedBody(BaseModel):
    items: list[UnmanagedItemRef] = Field(min_length=1)


class AddRepoBody(BaseModel):
    repoUrl: str
    name: str | None = None
    branch: str = "main"
    skillsRoot: str = ""


def _raise_conflict(exc: SkillConflictError) -> None:
    raise HTTPException(
        status_code=409,
        detail={
            "code": exc.code,
            "message": str(exc),
            "targetPath": exc.target_path,
        },
    ) from exc


@router.get("")
async def get_skills_overview():
    return await asyncio.to_thread(list_skills_overview)


@router.post("", status_code=201)
async def create_skill(body: CreateSkillBody):
    try:
        if body.mode == "create":
            if not body.slug:
                raise ValueError("slug is required for mode=create")
            skill = await asyncio.to_thread(
                create_local_skill,
                slug=body.slug,
                name=body.name,
                description=body.description,
                content=body.content,
                target_ids=body.targetIds,
            )
        elif body.mode == "import_dir":
            if not body.sourceDir:
                raise ValueError("sourceDir is required for mode=import_dir")
            skill = await asyncio.to_thread(
                import_local_dir,
                source_dir=body.sourceDir,
                slug=body.slug,
                target_ids=body.targetIds,
                overwrite=body.overwrite,
            )
        else:
            if not body.repoUrl:
                raise ValueError("repoUrl is required for mode=install_git")
            skill = await asyncio.to_thread(
                install_from_git,
                repo_url=body.repoUrl,
                branch=body.branch,
                subpath=body.subpath,
                slug=body.slug,
                repo_id=body.repoId,
                target_ids=body.targetIds,
                overwrite=body.overwrite,
            )
        return {"skill": skill}
    except SkillConflictError as exc:
        _raise_conflict(exc)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/batch-toggle")
async def post_batch_toggle(body: BatchToggleBody):
    try:
        result = await asyncio.to_thread(
            batch_toggle_target,
            skill_ids=body.skillIds,
            target_id=body.targetId,
            enabled=body.enabled,
            force=body.force,
        )
        return result
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/sync-all")
async def post_sync_all():
    return await asyncio.to_thread(sync_all_deployments)


@router.post("/open-ssot")
async def post_open_ssot():
    try:
        await asyncio.to_thread(open_directory_in_file_manager, get_ssot_root())
        return {"ok": True, "path": str(get_ssot_root())}
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/unmanaged")
async def get_unmanaged():
    items = await asyncio.to_thread(scan_unmanaged)
    return {"items": items}


@router.post("/unmanaged/import")
async def post_import_unmanaged(body: ImportUnmanagedBody):
    result = await asyncio.to_thread(
        import_unmanaged,
        [item.model_dump() for item in body.items],
        mode=body.mode,
        on_conflict=body.onConflict,
    )
    return result


@router.post("/unmanaged/ignore")
async def post_ignore_unmanaged(body: IgnoreUnmanagedBody):
    count = await asyncio.to_thread(
        ignore_unmanaged,
        [item.model_dump() for item in body.items],
    )
    return {"ok": True, "ignoredCount": count}


@router.get("/repos")
async def get_repos():
    repos = await asyncio.to_thread(list_repos)
    return {"repos": repos}


@router.post("/repos", status_code=201)
async def post_repo(body: AddRepoBody):
    try:
        repo = await add_repo(
            repo_url=body.repoUrl,
            name=body.name,
            branch=body.branch,
            skills_root=body.skillsRoot,
        )
        return {"repo": repo}
    except SkillConflictError as exc:
        _raise_conflict(exc)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.delete("/repos/{repo_id}")
async def delete_repo_endpoint(repo_id: str):
    try:
        await asyncio.to_thread(delete_repo, repo_id)
        return {"ok": True}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/discover")
async def get_discover(refresh: bool = False):
    items = await list_discover_skills(refresh=refresh)
    return {"items": items}


@router.post("/check-updates")
async def post_check_updates():
    return await asyncio.to_thread(check_updates)


@router.get("/{skill_id}")
async def get_skill(skill_id: str):
    try:
        skill = await asyncio.to_thread(get_skill_detail, skill_id)
        return {"skill": skill}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/{skill_id}")
async def patch_skill(skill_id: str, body: UpdateSkillBody):
    try:
        skill = await asyncio.to_thread(update_skill_content, skill_id, body.content)
        return {"skill": skill}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{skill_id}")
async def delete_skill_endpoint(skill_id: str, force: bool = False):
    try:
        await asyncio.to_thread(delete_skill, skill_id, force=force)
        return {"ok": True}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SkillConflictError as exc:
        _raise_conflict(exc)


@router.post("/{skill_id}/targets/{target_id:path}")
async def post_toggle_target(skill_id: str, target_id: str, body: ToggleTargetBody):
    try:
        deployment = await asyncio.to_thread(
            toggle_skill_target,
            skill_id,
            target_id,
            enabled=body.enabled,
            force=body.force,
        )
        return {"deployment": deployment}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SkillConflictError as exc:
        _raise_conflict(exc)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{skill_id}/update")
async def post_update_skill(skill_id: str):
    try:
        skill = await asyncio.to_thread(update_git_skill, skill_id)
        return {"skill": skill}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/{skill_id}/open-dir")
async def post_open_skill_dir(skill_id: str):
    try:
        detail = await asyncio.to_thread(get_skill_detail, skill_id)
        skill_dir = resolve_ssot_skill_dir(detail["slug"])
        await asyncio.to_thread(open_directory_in_file_manager, skill_dir)
        return {"ok": True, "path": str(skill_dir)}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
