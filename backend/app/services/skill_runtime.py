from __future__ import annotations

from typing import Any

from app.db.client import db_read
from app.services.skill_parser import (
    find_skill_md,
    list_skill_files,
    resolve_ssot_skill_dir,
    validate_slug,
)

BUILTIN_TARGET_ID = "agenthub-builtin"
MAX_SKILL_CONTENT_CHARS = 60_000


def _target_ids_for_agent(agent_id: str | None) -> tuple[str, ...]:
    if agent_id:
        return (f"agent:{agent_id}", BUILTIN_TARGET_ID)
    return (BUILTIN_TARGET_ID,)


def list_enabled_builtin_skills(agent_id: str | None = None) -> list[dict[str, str]]:
    target_ids = _target_ids_for_agent(agent_id)
    placeholders = ",".join("?" for _ in target_ids)
    with db_read() as conn:
        rows = conn.execute(
            f"""SELECT DISTINCT s.slug, s.name, s.description
                FROM skills s
                JOIN skill_deployments d ON d.skill_id = s.id
                WHERE d.target_id IN ({placeholders}) AND d.enabled = 1
                ORDER BY s.slug ASC""",
            target_ids,
        ).fetchall()
    return [
        {
            "slug": row["slug"],
            "name": row["name"],
            "description": row["description"] or "",
        }
        for row in rows
    ]


def build_available_skills_prompt_block(agent_id: str | None = None) -> str:
    skills = list_enabled_builtin_skills(agent_id)
    if not skills:
        return ""
    lines = [
        "<available_skills>",
        "The following skills are enabled for this agent. When a task matches a skill's description, "
        "call the `read_skill` tool with its `slug` to load the full instructions before proceeding.",
    ]
    for item in skills:
        desc = item["description"].replace("\n", " ").strip()
        lines.append(f"- {item['slug']} ({item['name']}): {desc}")
    lines.append("</available_skills>")
    return "\n".join(lines)


def read_enabled_skill(
    slug: str,
    file_path: str | None = None,
    *,
    agent_id: str | None = None,
) -> dict[str, Any]:
    valid_slug = validate_slug(slug)
    target_ids = _target_ids_for_agent(agent_id)
    placeholders = ",".join("?" for _ in target_ids)
    with db_read() as conn:
        row = conn.execute(
            f"""SELECT s.slug, s.name, s.description
                FROM skills s
                JOIN skill_deployments d ON d.skill_id = s.id
                WHERE s.slug = ? AND d.target_id IN ({placeholders}) AND d.enabled = 1
                LIMIT 1""",
            (valid_slug, *target_ids),
        ).fetchone()
    if not row:
        raise LookupError(f"Skill '{valid_slug}' is not enabled for this agent")

    skill_dir = resolve_ssot_skill_dir(valid_slug)
    if not skill_dir.is_dir():
        raise FileNotFoundError(f"Skill directory missing for '{valid_slug}'")

    if file_path and file_path.strip():
        rel = file_path.strip().replace("\\", "/").lstrip("/")
        candidate = (skill_dir / rel).resolve()
        if candidate != skill_dir and skill_dir not in candidate.parents:
            raise ValueError(f"File path escapes skill directory: {file_path}")
        if not candidate.is_file():
            raise FileNotFoundError(f"File '{rel}' not found in skill '{valid_slug}'")
        target_file = candidate
        rel_display = candidate.relative_to(skill_dir).as_posix()
    else:
        skill_md = find_skill_md(skill_dir)
        if not skill_md:
            raise FileNotFoundError(f"SKILL.md not found for skill '{valid_slug}'")
        target_file = skill_md
        rel_display = skill_md.name

    content = target_file.read_text(encoding="utf-8", errors="replace")
    truncated = len(content) > MAX_SKILL_CONTENT_CHARS
    if truncated:
        content = content[:MAX_SKILL_CONTENT_CHARS]

    return {
        "slug": row["slug"],
        "name": row["name"],
        "file": rel_display,
        "content": content,
        "truncated": truncated,
        "files": [f["path"] for f in list_skill_files(skill_dir)],
    }
