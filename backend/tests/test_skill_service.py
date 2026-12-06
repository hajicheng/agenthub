from __future__ import annotations

from pathlib import Path
import pytest

from app.db.client import close_db, init_db
from app.services import skill_service
from app.services.skill_targets import SkillTarget


@pytest.fixture()
def isolated_skills_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    cli_dir = tmp_path / "mock-claude-skills"
    cli_dir.mkdir(parents=True)

    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(data_dir))
    close_db()
    init_db()

    fake_targets = [
        SkillTarget(
            id="agenthub-builtin",
            name="AgentHub 内置",
            icon="agenthub",
            kind="agenthub_builtin",
            skillsDir=None,
            detected=True,
        ),
        SkillTarget(
            id="claude-code",
            name="Claude Code",
            icon="claude",
            kind="local_cli",
            skillsDir=str(cli_dir),
            detected=True,
        ),
    ]

    def _fake_list_targets(enabled_counts=None):
        counts = enabled_counts or {}
        return [
            t.model_copy(update={"enabledCount": counts.get(t.id, 0)})
            for t in fake_targets
        ]

    def _fake_get_target(target_id: str):
        for t in fake_targets:
            if t.id == target_id:
                return t
        return None

    monkeypatch.setattr(skill_service, "list_targets", _fake_list_targets)
    monkeypatch.setattr(skill_service, "get_target", _fake_get_target)

    yield {"data_dir": data_dir, "cli_dir": cli_dir}
    close_db()


def test_skill_crud_and_matrix_toggle(isolated_skills_env) -> None:
    cli_dir: Path = isolated_skills_env["cli_dir"]

    created = skill_service.create_local_skill(
        slug="code-review",
        name="Code Review",
        description="Thorough code review checklist.",
        target_ids=["claude-code"],
    )
    assert created["slug"] == "code-review"
    assert created["deployments"]["claude-code"]["enabled"] is True
    assert (cli_dir / "code-review" / "SKILL.md").is_file()

    # Edit SKILL.md updates parsed metadata
    updated = skill_service.update_skill_content(
        created["id"],
        "---\nname: Deep Review\ndescription: Updated description.\n---\n\n# Body\n",
    )
    assert updated["name"] == "Deep Review"
    assert updated["description"] == "Updated description."

    # Toggle off removes link from cli_dir
    skill_service.toggle_skill_target(created["id"], "claude-code", enabled=False)
    assert not (cli_dir / "code-review").exists()

    # Delete removes SSOT and DB row
    skill_service.delete_skill(created["id"])
    overview = skill_service.list_skills_overview()
    assert overview["skills"] == []


def test_unmanaged_scan_import_rename_and_ignore(isolated_skills_env) -> None:
    cli_dir: Path = isolated_skills_env["cli_dir"]

    # Create one unmanaged valid skill, one folder without SKILL.md, one hidden folder
    u1 = cli_dir / "tdd-flow"
    u1.mkdir()
    (u1 / "SKILL.md").write_text("---\nname: TDD Flow\ndescription: Red green refactor\n---\n", encoding="utf-8")

    (cli_dir / "not-a-skill").mkdir()
    (cli_dir / "not-a-skill" / "README.md").write_text("hi", encoding="utf-8")

    (cli_dir / ".hidden").mkdir()
    (cli_dir / ".hidden" / "SKILL.md").write_text("---\nname: Hidden\n---\n", encoding="utf-8")

    unmanaged = skill_service.scan_unmanaged()
    assert len(unmanaged) == 1
    assert unmanaged[0]["slug"] == "tdd-flow"

    # Pre-create same slug in SSOT to verify conflict detection + rename import
    skill_service.create_local_skill(slug="tdd-flow", name="Existing TDD")
    unmanaged2 = skill_service.scan_unmanaged()
    assert unmanaged2[0]["conflict"] is True

    res = skill_service.import_unmanaged(
        [{"targetId": "claude-code", "rawPath": str(u1), "slug": "tdd-flow"}],
        mode="copy_only",
        on_conflict="rename",
    )
    assert len(res["imported"]) == 1
    assert res["imported"][0]["slug"] == "tdd-flow-2"

    # Ignore the unmanaged path -> no longer reported
    ignored = skill_service.ignore_unmanaged([{"targetId": "claude-code", "rawPath": str(u1)}])
    assert ignored == 1
    assert skill_service.scan_unmanaged() == []
