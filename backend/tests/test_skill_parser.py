from __future__ import annotations

from pathlib import Path
import pytest

from app.services.skill_parser import (
    compute_dir_hash,
    parse_skill_md,
    slugify,
    validate_slug,
)


def test_validate_slug_accepts_valid_and_rejects_traversal() -> None:
    assert validate_slug("diagnosing-bugs") == "diagnosing-bugs"
    assert validate_slug("My_Skill_01") == "my_skill_01"

    for bad in ("", "../etc", "a/b", "a\\b", "-leading", "_leading", "a b", "x" * 65):
        with pytest.raises(ValueError):
            validate_slug(bad)


def test_slugify_normalizes_names() -> None:
    assert slugify("My Cool Skill!") == "my-cool-skill"
    assert slugify("___") == "skill"


def test_parse_skill_md_frontmatter_and_fallbacks() -> None:
    content = """---
name: diagnosing-bugs
description: "Diagnosis loop for hard bugs."
---

# Heading
Body text.
"""
    name, desc = parse_skill_md(content, "fallback-slug")
    assert name == "diagnosing-bugs"
    assert desc == "Diagnosis loop for hard bugs."

    # Missing frontmatter falls back to slug and first non-heading paragraph
    plain = "# Title\n\nFirst paragraph explains the skill clearly.\n\nSecond paragraph."
    name2, desc2 = parse_skill_md(plain, "plain-skill")
    assert name2 == "plain-skill"
    assert desc2 == "First paragraph explains the skill clearly."

    # Malformed frontmatter (unclosed ---) should not crash
    broken = "---\nname: oops\nno closing fence\n"
    name3, _ = parse_skill_md(broken, "broken-skill")
    assert name3 == "broken-skill"


def test_compute_dir_hash_stable_and_ignores_metadata_dirs(tmp_path: Path) -> None:
    skill_dir = tmp_path / "demo"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("---\nname: demo\n---\nHello", encoding="utf-8")
    (skill_dir / "references").mkdir()
    (skill_dir / "references" / "ref.md").write_text("Reference", encoding="utf-8")

    h1 = compute_dir_hash(skill_dir)
    # Ignored dirs should not change hash
    (skill_dir / ".git").mkdir()
    (skill_dir / ".git" / "HEAD").write_text("ref: refs/heads/main", encoding="utf-8")
    (skill_dir / "__pycache__").mkdir()
    (skill_dir / "__pycache__" / "a.pyc").write_bytes(b"\x00\x01")
    h2 = compute_dir_hash(skill_dir)
    assert h1 == h2

    # Content change updates hash
    (skill_dir / "SKILL.md").write_text("---\nname: demo\n---\nUpdated", encoding="utf-8")
    h3 = compute_dir_hash(skill_dir)
    assert h3 != h1
