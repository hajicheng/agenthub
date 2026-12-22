from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

# Repo root is one level above backend/
BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent

# Load .env.local then .env from repo root (matching Next.js precedence without overriding real env)
for env_file in (REPO_ROOT / ".env.local", REPO_ROOT / ".env"):
    if env_file.is_file():
        load_dotenv(env_file, override=False)


def get_data_dir() -> Path:
    env_dir = os.environ.get("AGENTHUB_DATA_DIR")
    if env_dir:
        return Path(env_dir).resolve()
    return (REPO_ROOT / ".agenthub-data").resolve()


def get_db_path() -> Path:
    return get_data_dir() / "agenthub.db"


def get_workspaces_root(mode: str = "sandbox") -> Path:
    if mode == "local":
        # Local conversations keep uploads separate from the bound checkout.
        return get_data_dir() / "workspaces"
    override = os.environ.get("AGENTHUB_WORKSPACES_DIR")
    root = Path(override).expanduser() if override else Path.home() / ".agenthub" / "workspaces"
    if not root.is_absolute():
        raise ValueError("AGENTHUB_WORKSPACES_DIR 必须是绝对路径")
    root = root.resolve()
    if checkout := containing_checkout(root):
        raise ValueError(f"无项目工作目录位于 Git 仓库 {checkout} 内，请将 AGENTHUB_WORKSPACES_DIR 设为仓库外的目录")
    return root


def containing_checkout(root: Path) -> Path | None:
    for folder in (root, *root.parents):
        try:
            (folder / ".git").lstat()
        except FileNotFoundError:
            continue
        return folder
    return None


def get_deployments_root() -> Path:
    return get_data_dir() / "deployments"


def get_tool_logs_root() -> Path:
    return get_data_dir() / "tool-logs"


def get_skills_root() -> Path:
    return get_data_dir() / "skills"


def get_bots_root() -> Path:
    return get_data_dir() / "bots"


PIN_LIMIT_PER_CONVERSATION = 5
DEFAULT_COMPANION_PORT = 3001
APP_VERSION = "0.1.0"
