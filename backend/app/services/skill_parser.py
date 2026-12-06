from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from app.config import get_skills_root

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
IGNORED_DIRS = frozenset({".git", "__pycache__", "node_modules"})


def validate_slug(slug: str) -> str:
    cleaned = slug.strip().lower()
    if not SLUG_RE.fullmatch(cleaned):
        raise ValueError(
            "Invalid skill slug: must start with [a-z0-9] and contain only [a-z0-9_-] (max 64 chars)"
        )
    return cleaned


def slugify(raw: str) -> str:
    text = raw.strip().lower()
    text = re.sub(r"[^a-z0-9_-]+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-_")
    if not text or not text[0].isalnum():
        text = f"skill-{text}" if text else "skill"
    return text[:64]


def get_ssot_root() -> Path:
    root = get_skills_root().resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def resolve_ssot_skill_dir(slug: str) -> Path:
    valid = validate_slug(slug)
    root = get_ssot_root()
    target = (root / valid).resolve()
    if target.parent != root:
        raise ValueError(f"Skill path escapes SSOT root: {slug}")
    return target


def find_skill_md(skill_dir: Path) -> Path | None:
    for candidate in ("SKILL.md", "skill.md"):
        path = skill_dir / candidate
        if path.is_file():
            return path
    return None


def _strip_yaml_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.startswith("---\n") and normalized != "---":
        return {}, normalized
    lines = normalized.split("\n")
    end_idx = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx == -1:
        return {}, normalized

    fm_lines = lines[1:end_idx]
    body = "\n".join(lines[end_idx + 1 :])
    meta: dict[str, str] = {}
    i = 0
    while i < len(fm_lines):
        line = fm_lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in line:
            i += 1
            continue
        key, _, rest = line.partition(":")
        key = key.strip().lower()
        val = rest.strip()
        if val in ("|", ">", "|-", ">-"):
            block_lines: list[str] = []
            i += 1
            while i < len(fm_lines):
                nxt = fm_lines[i]
                if nxt.startswith((" ", "\t")) or nxt.strip() == "":
                    block_lines.append(nxt.strip())
                    i += 1
                else:
                    break
            joiner = "\n" if val.startswith("|") else " "
            meta[key] = joiner.join(part for part in block_lines if part).strip()
            continue
        meta[key] = _strip_yaml_quotes(val).strip()
        i += 1
    return meta, body


def _extract_first_paragraph(body: str) -> str:
    paragraphs: list[str] = []
    current: list[str] = []
    in_code_fence = False
    for line in body.split("\n"):
        s = line.strip()
        if s.startswith("```"):
            in_code_fence = not in_code_fence
            continue
        if in_code_fence:
            continue
        if not s:
            if current:
                paragraphs.append(" ".join(current))
                current = []
            continue
        if s.startswith("#") or s.startswith("---"):
            continue
        current.append(s)
    if current:
        paragraphs.append(" ".join(current))
    if not paragraphs:
        return ""
    return paragraphs[0][:200].strip()


def parse_skill_md(content: str, fallback_slug: str) -> tuple[str, str]:
    meta, body = _parse_frontmatter(content)
    name = (meta.get("name") or "").strip() or fallback_slug
    description = (meta.get("description") or "").strip()
    if not description:
        description = _extract_first_paragraph(body)
    return name, description


def parse_skill_dir(skill_dir: Path, fallback_slug: str) -> tuple[str, str]:
    skill_md = find_skill_md(skill_dir)
    if not skill_md:
        raise ValueError(f"SKILL.md not found in {skill_dir}")
    content = skill_md.read_text(encoding="utf-8", errors="replace")
    return parse_skill_md(content, fallback_slug)


def compute_dir_hash(skill_dir: Path) -> str:
    hasher = hashlib.sha256()
    root = skill_dir.resolve()
    files: list[tuple[str, Path]] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in IGNORED_DIRS for part in rel.parts):
            continue
        files.append((rel.as_posix(), path))
    files.sort(key=lambda item: item[0])
    for rel_posix, path in files:
        hasher.update(rel_posix.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(path.read_bytes())
        hasher.update(b"\x00")
    return hasher.hexdigest()


def count_skill_files(skill_dir: Path) -> int:
    root = skill_dir.resolve()
    count = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in IGNORED_DIRS for part in rel.parts):
            continue
        count += 1
    return count


def list_skill_files(skill_dir: Path) -> list[dict[str, Any]]:
    root = skill_dir.resolve()
    entries: list[dict[str, Any]] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in IGNORED_DIRS for part in rel.parts):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        entries.append({"path": rel.as_posix(), "size": size})
    entries.sort(key=lambda item: (0 if item["path"].lower() == "skill.md" else 1, item["path"]))
    return entries
