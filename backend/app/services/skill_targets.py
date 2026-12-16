from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app.config import get_data_dir
from app.db.client import db_read


class SkillTarget(BaseModel):
    id: str
    name: str
    icon: str
    avatar: str | None = None
    description: str | None = None
    kind: Literal["agent", "local_cli", "provider_instance", "agenthub_builtin"]
    skillsDir: str | None
    detected: bool
    enabledCount: int = 0
    compatReadDirs: list[str] = []


def _builtin_cli_specs() -> list[tuple[str, str, str, Path, list[Path]]]:
    home = Path.home()
    return [
        ("claude-code", "Claude Code", "claude", home / ".claude" / "skills", []),
        ("codex", "Codex", "codex", home / ".codex" / "skills", []),
        ("hermes", "Hermes", "hermes", home / ".hermes" / "skills", []),
        ("deepseek-harness", "DeepSeek Harness", "deepseek-harness", home / ".dsh" / "skills", []),
        ("workbuddy", "WorkBuddy", "workbuddy", home / ".workbuddy" / "skills", []),
        (
            "antigravity",
            "Antigravity",
            "antigravity",
            home / ".gemini" / "antigravity" / "skills",
            [home / ".gemini" / "config" / "skills"],
        ),
        ("gemini-cli", "Gemini CLI", "gemini", home / ".gemini" / "skills", []),
        ("cursor", "Cursor", "cursor", home / ".cursor" / "skills", []),
        ("opencode", "OpenCode", "opencode", home / ".config" / "opencode" / "skills", []),
        ("kiro", "Kiro", "kiro", home / ".kiro" / "skills", []),
        ("pi", "Pi", "pi", home / ".pi" / "agent" / "skills", []),
        ("windsurf", "Windsurf", "windsurf", home / ".codeium" / "windsurf" / "skills", []),
        ("copilot", "GitHub Copilot", "copilot", home / ".copilot" / "skills", []),
    ]


def _is_cli_detected(skills_dir: Path, compat_dirs: list[Path]) -> bool:
    if skills_dir.exists() or skills_dir.parent.exists():
        return True
    return any(d.exists() for d in compat_dirs)


def _provider_isolated_skills_dir(instance_id: str, driver_kind: str) -> Path:
    root = (get_data_dir() / "providers").resolve()
    home_name = {
        "codex": "codex-home",
        "claude-code-cli": "claude-home",
        "deepseek-harness": "dsh-home",
        "opencode": "opencode-home",
        "pi": "pi-home",
        "cursor": "cursor-home",
        "muse": "muse-home",
    }.get(driver_kind, "acp-home")
    home = root / instance_id / home_name
    if driver_kind == "codex":
        return home / "isolated" / "skills"
    if driver_kind == "claude-code-cli":
        return home / "skills"
    if driver_kind == "pi":
        return home / "agent" / "skills"
    if driver_kind == "opencode":
        return home / "config" / "opencode" / "skills"
    if driver_kind == "cursor":
        return home / "skills"
    if driver_kind == "antigravity":
        return home / ".gemini" / "antigravity" / "skills"
    return home / "skills"


def _provider_icon(driver_kind: str) -> str:
    return {
        "codex": "codex",
        "claude-code-cli": "claude",
        "antigravity": "antigravity",
        "cursor": "cursor",
        "opencode": "opencode",
        "kiro": "kiro",
        "pi": "pi",
    }.get(driver_kind, "provider")


def list_targets(enabled_counts: dict[str, int] | None = None) -> list[SkillTarget]:
    counts = enabled_counts or {}
    targets: list[SkillTarget] = []

    # 1. AgentHub per-Agent targets (direct Skill -> Agent dispatch)
    try:
        with db_read() as conn:
            agent_rows = conn.execute(
                "SELECT id, name, avatar, description FROM agents ORDER BY is_orchestrator DESC, is_builtin DESC, created_at ASC"
            ).fetchall()
    except Exception:
        agent_rows = []

    for row in agent_rows:
        tid = f"agent:{row['id']}"
        targets.append(
            SkillTarget(
                id=tid,
                name=row["name"],
                icon="agent",
                avatar=row["avatar"],
                description=row["description"],
                kind="agent",
                skillsDir=None,
                detected=True,
                enabledCount=counts.get(tid, 0),
            )
        )

    # 2. Global AgentHub builtin fallback target (applies to all agents)
    targets.append(
        SkillTarget(
            id="agenthub-builtin",
            name="全部 Agent (全局)",
            icon="agenthub",
            description="勾选后对 AgentHub 内所有内置与自建 Agent 生效",
            kind="agenthub_builtin",
            skillsDir=None,
            detected=True,
            enabledCount=counts.get("agenthub-builtin", 0),
        )
    )

    # 3. Local CLI tools
    for tid, name, icon, skills_dir, compat_dirs in _builtin_cli_specs():
        targets.append(
            SkillTarget(
                id=tid,
                name=name,
                icon=icon,
                kind="local_cli",
                skillsDir=str(skills_dir),
                detected=_is_cli_detected(skills_dir, compat_dirs),
                enabledCount=counts.get(tid, 0),
                compatReadDirs=[str(d) for d in compat_dirs],
            )
        )

    # 4. Dynamic targets from isolated external provider instances (Spec 22)
    try:
        with db_read() as conn:
            rows = conn.execute(
                "SELECT id, driver_kind, display_name, enabled, config_json FROM provider_instances WHERE enabled = 1 ORDER BY created_at, id"
            ).fetchall()
    except Exception:
        rows = []

    for row in rows:
        try:
            cfg = json.loads(row["config_json"] or "{}")
        except Exception:
            cfg = {}
        if cfg.get("homeMode", "inherit_user") != "isolated":
            continue
        tid = f"provider:{row['id']}"
        skills_dir = _provider_isolated_skills_dir(row["id"], row["driver_kind"])
        targets.append(
            SkillTarget(
                id=tid,
                name=f"{row['display_name']} (隔离)",
                icon=_provider_icon(row["driver_kind"]),
                kind="provider_instance",
                skillsDir=str(skills_dir),
                detected=skills_dir.exists() or skills_dir.parent.exists(),
                enabledCount=counts.get(tid, 0),
            )
        )

    return targets


def get_target(target_id: str) -> SkillTarget | None:
    for target in list_targets():
        if target.id == target_id:
            return target
    return None
