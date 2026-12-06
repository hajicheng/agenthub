from __future__ import annotations

from pathlib import Path
import shutil
import pytest

from app.services.skill_parser import compute_dir_hash
from app.services.skill_sync import (
    SkillConflictError,
    deploy_skill,
    is_link_or_junction,
    resync_copy_deployment,
    undeploy_skill,
)
from app.services.skill_targets import SkillTarget


def _make_target(target_dir: Path) -> SkillTarget:
    return SkillTarget(
        id="test-cli",
        name="Test CLI",
        icon="claude",
        kind="local_cli",
        skillsDir=str(target_dir),
        detected=True,
    )


def test_deploy_idempotent_and_safe_undeploy_preserves_ssot(tmp_path: Path) -> None:
    ssot_dir = tmp_path / "ssot" / "demo-skill"
    ssot_dir.mkdir(parents=True)
    skill_md = ssot_dir / "SKILL.md"
    skill_md.write_text("---\nname: demo-skill\ndescription: demo\n---\nBody", encoding="utf-8")
    content_hash = compute_dir_hash(ssot_dir)

    target_dir = tmp_path / "target-skills"
    target = _make_target(target_dir)

    res1 = deploy_skill(ssot_dir, "demo-skill", content_hash, target)
    assert res1["syncStatus"] == "synced"
    assert res1["syncMode"] in ("junction", "symlink", "copy")
    dst = target_dir / "demo-skill"
    assert (dst / "SKILL.md").is_file()

    # Idempotent re-deploy when already linked to same SSOT
    if is_link_or_junction(dst):
        res2 = deploy_skill(ssot_dir, "demo-skill", content_hash, target)
        assert res2["syncStatus"] == "synced"

    # Undeploy must NOT delete SSOT source files
    undeploy_skill(
        "demo-skill",
        target,
        sync_mode=res1["syncMode"],
        synced_hash=res1["syncedHash"],
    )
    assert not dst.exists()
    assert not is_link_or_junction(dst)
    assert skill_md.is_file()
    assert skill_md.read_text(encoding="utf-8").endswith("Body")


def test_deploy_conflict_on_unmanaged_dir_and_force_override(tmp_path: Path) -> None:
    ssot_dir = tmp_path / "ssot" / "my-skill"
    ssot_dir.mkdir(parents=True)
    (ssot_dir / "SKILL.md").write_text("---\nname: my-skill\n---\nSSOT", encoding="utf-8")
    content_hash = compute_dir_hash(ssot_dir)

    target_dir = tmp_path / "target-skills"
    unmanaged = target_dir / "my-skill"
    unmanaged.mkdir(parents=True)
    (unmanaged / "SKILL.md").write_text("---\nname: my-skill\n---\nLocal", encoding="utf-8")
    target = _make_target(target_dir)

    with pytest.raises(SkillConflictError) as exc_info:
        deploy_skill(ssot_dir, "my-skill", content_hash, target, force=False)
    assert exc_info.value.code == "unmanaged_dir_exists"

    # Force replaces unmanaged directory
    res = deploy_skill(ssot_dir, "my-skill", content_hash, target, force=True)
    assert res["syncStatus"] == "synced"
    assert (unmanaged / "SKILL.md").read_text(encoding="utf-8").endswith("SSOT")


def test_copy_drift_conflict_on_undeploy_and_resync(tmp_path: Path) -> None:
    ssot_dir = tmp_path / "ssot" / "copy-skill"
    ssot_dir.mkdir(parents=True)
    (ssot_dir / "SKILL.md").write_text("---\nname: copy-skill\n---\nv1", encoding="utf-8")
    h1 = compute_dir_hash(ssot_dir)

    target_dir = tmp_path / "target-skills"
    target = _make_target(target_dir)
    dst = target_dir / "copy-skill"
    shutil.copytree(ssot_dir, dst)

    # Modify target copy externally -> undeploy without force raises 409 conflict
    (dst / "SKILL.md").write_text("---\nname: copy-skill\n---\nexternally edited", encoding="utf-8")
    with pytest.raises(SkillConflictError) as exc_info:
        undeploy_skill("copy-skill", target, sync_mode="copy", synced_hash=h1, force=False)
    assert exc_info.value.code == "copy_drifted"

    # Resync overwrites copy with SSOT content
    (ssot_dir / "SKILL.md").write_text("---\nname: copy-skill\n---\nv2", encoding="utf-8")
    h2 = compute_dir_hash(ssot_dir)
    res = resync_copy_deployment(ssot_dir, "copy-skill", h2, target)
    assert res["syncMode"] == "copy"
    assert res["syncedHash"] == h2
    assert (dst / "SKILL.md").read_text(encoding="utf-8").endswith("v2")

    # Now hash matches -> undeploy succeeds without force
    undeploy_skill("copy-skill", target, sync_mode="copy", synced_hash=h2, force=False)
    assert not dst.exists()
