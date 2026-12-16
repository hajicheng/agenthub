from __future__ import annotations

import asyncio
from pathlib import Path
import pytest

from app.db.client import close_db, init_db
from app.services import skill_service, skill_targets
from app.services.skill_runtime import (
    build_available_skills_prompt_block,
    read_enabled_skill,
)
from app.tools.registry import tool_registry
from app.tools.types import ToolContext


@pytest.fixture()
def isolated_runtime_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(skill_targets, "_builtin_cli_specs", lambda: [])
    close_db()
    init_db()
    yield tmp_path
    close_db()


def test_builtin_skill_prompt_injection_and_read_skill_tool(isolated_runtime_env: Path) -> None:
    # No enabled skills -> empty prompt block
    assert build_available_skills_prompt_block() == ""

    skill = skill_service.create_local_skill(
        slug="perf-audit",
        name="Perf Audit",
        description="Audit performance bottlenecks systematically.",
        content="---\nname: Perf Audit\ndescription: Audit performance bottlenecks systematically.\n---\n\nStep 1: Profile.",
    )
    # Add bundled reference file
    ref_dir = Path(skill["ssotPath"]) / "references"
    ref_dir.mkdir()
    (ref_dir / "checklist.md").write_text("Check flamegraph.", encoding="utf-8")

    # Disabled by default -> still not exposed
    assert build_available_skills_prompt_block() == ""
    with pytest.raises(LookupError):
        read_enabled_skill("perf-audit")

    # Enable for agenthub-builtin
    skill_service.toggle_skill_target(skill["id"], "agenthub-builtin", enabled=True)
    block = build_available_skills_prompt_block()
    assert "<available_skills>" in block
    assert "perf-audit (Perf Audit)" in block

    # Execute read_skill via ToolRegistry
    ctx = ToolContext(
        conversation_id="conv_test",
        workspace_path=str(isolated_runtime_env),
        agent_id="ag_test",
        run_id="run_test",
        abort_event=asyncio.Event(),
    )
    res = asyncio.run(tool_registry.execute("read_skill", {"slug": "perf-audit"}, ctx))
    assert res.ok is True
    assert "Step 1: Profile." in res.value["content"]
    assert "references/checklist.md" in res.value["files"]

    # Read bundled reference file
    ref_res = asyncio.run(
        tool_registry.execute("read_skill", {"slug": "perf-audit", "file": "references/checklist.md"}, ctx)
    )
    assert ref_res.ok is True
    assert ref_res.value["content"] == "Check flamegraph."

    # Path traversal blocked
    bad_res = asyncio.run(
        tool_registry.execute("read_skill", {"slug": "perf-audit", "file": "../../etc/passwd"}, ctx)
    )
    assert bad_res.ok is False

    # Disable again -> immediately unavailable
    skill_service.toggle_skill_target(skill["id"], "agenthub-builtin", enabled=False)
    assert build_available_skills_prompt_block() == ""


def test_per_agent_skill_dispatch_isolation(isolated_runtime_env: Path) -> None:
    skill = skill_service.create_local_skill(
        slug="frontend-kit",
        name="Frontend Kit",
        description="React and CSS best practices.",
        content="---\nname: Frontend Kit\ndescription: React and CSS best practices.\n---\n\nUse semantic HTML.",
    )

    # Dispatch only to ag_frontend (built-in agent seeded by init_db)
    skill_service.toggle_skill_target(skill["id"], "agent:ag_frontend", enabled=True)

    # ag_frontend sees it and can read it
    fe_block = build_available_skills_prompt_block("ag_frontend")
    assert "frontend-kit (Frontend Kit)" in fe_block
    fe_res = read_enabled_skill("frontend-kit", agent_id="ag_frontend")
    assert "Use semantic HTML." in fe_res["content"]

    # ag_pm does NOT see it and cannot read it
    assert build_available_skills_prompt_block("ag_pm") == ""
    with pytest.raises(LookupError):
        read_enabled_skill("frontend-kit", agent_id="ag_pm")

    # Uncheck ag_frontend -> immediately revoked
    skill_service.toggle_skill_target(skill["id"], "agent:ag_frontend", enabled=False)
    assert build_available_skills_prompt_block("ag_frontend") == ""
