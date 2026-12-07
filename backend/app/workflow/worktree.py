"""Git worktree isolation for parallel coding nodes (spec 24 §5.1.3, Phase 2)."""
import asyncio
import re
import shutil
import subprocess
from pathlib import Path

from app.config import get_data_dir

DIFF_LIMIT = 20000
GIT_TIMEOUT_SECONDS = 60


class WorktreeError(RuntimeError):
    pass


def _safe(value: str) -> str:
    return re.sub(r'[^\w.-]+', '_', value)


def _git(cwd: str | Path, *args: str) -> str:
    try:
        done = subprocess.run(['git', *args], cwd=str(cwd), capture_output=True, text=True, encoding='utf-8',
                              errors='replace', timeout=GIT_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorktreeError(f'git {args[0]} failed: {exc}') from exc
    if done.returncode:
        raise WorktreeError(f'git {args[0]} failed: {(done.stderr or done.stdout).strip()[:500]}')
    return done.stdout


def is_git_repo(cwd: str) -> bool:
    try:
        return _git(cwd, 'rev-parse', '--is-inside-work-tree').strip() == 'true'
    except WorktreeError:
        return False


def worktree_root(run_id: str) -> Path:
    return get_data_dir() / 'worktrees' / _safe(run_id)


def branch_name(run_id: str, node_id: str, attempt: int = 1) -> str:
    return f'agenthub/wf-{_safe(run_id)}-{_safe(node_id)}-a{attempt}'


class WorktreeCoordinator:
    """Creates, snapshots and reclaims one worktree per (run, node). Blocking git calls run in a thread."""

    def __init__(self):
        self.locks: dict[str, asyncio.Lock] = {}

    def _lock(self, repo: str) -> asyncio.Lock:
        # `git worktree add` mutates shared repo metadata; serialize per repository.
        return self.locks.setdefault(repo, asyncio.Lock())

    async def create(self, run_id: str, node_id: str, repo_cwd: str, attempt: int = 1) -> dict:
        # One checkout and branch per attempt: a rerun starts from the current HEAD, never from stale commits.
        path = worktree_root(run_id) / f'{_safe(node_id)}-a{attempt}'
        branch = branch_name(run_id, node_id, attempt)
        async with self._lock(repo_cwd):
            return await asyncio.to_thread(self._create, repo_cwd, path, branch)

    @staticmethod
    def _create(repo_cwd: str, path: Path, branch: str) -> dict:
        if not is_git_repo(repo_cwd):
            raise WorktreeError('Worktree isolation requires a Git repository workspace')
        top = Path(_git(repo_cwd, 'rev-parse', '--show-toplevel').strip())
        if path.exists():  # same attempt re-entered: reuse its checkout
            return {'path': str(path), 'branch': branch, 'repo': str(top),
                    'base': _git(top, 'merge-base', branch, 'HEAD').strip()}
        path.parent.mkdir(parents=True, exist_ok=True)
        base = _git(top, 'rev-parse', 'HEAD').strip()
        _git(top, 'worktree', 'prune')  # drop metadata left by a crashed earlier checkout
        _git(top, 'worktree', 'add', '-B', branch, str(path), base)
        return {'path': str(path), 'branch': branch, 'repo': str(top), 'base': base}

    async def collect(self, tree: dict) -> dict:
        return await asyncio.to_thread(self._collect, tree)

    @staticmethod
    def _collect(tree: dict) -> dict:
        path = tree['path']
        _git(path, 'add', '-A')
        if _git(path, 'status', '--porcelain').strip():
            _git(path, '-c', 'user.name=AgentHub', '-c', 'user.email=agenthub@localhost', '-c',
                 'commit.gpgsign=false', 'commit', '-q', '--no-verify', '-m',
                 f"agenthub workflow node {tree['branch']}")
        base = tree['base']
        head = _git(path, 'rev-parse', 'HEAD').strip()
        diff = _git(path, 'diff', base, head)
        return {'branch': tree['branch'], 'commit': head, 'baseCommit': base,
                'diffStat': _git(path, 'diff', '--stat', base, head).strip(),
                'diff': diff[:DIFF_LIMIT], 'diffTruncated': len(diff) > DIFF_LIMIT}

    async def cleanup(self, run_id: str) -> None:
        await asyncio.to_thread(self._cleanup, run_id)

    @staticmethod
    def _cleanup(run_id: str) -> None:
        root = worktree_root(run_id)
        if not root.exists():
            return
        for child in root.iterdir():
            try:
                top = _git(child, 'rev-parse', '--git-common-dir').strip()
                _git(Path(top).parent if Path(top).name == '.git' else child, 'worktree', 'remove', '--force', str(child))
            except WorktreeError:
                shutil.rmtree(child, ignore_errors=True)
        shutil.rmtree(root, ignore_errors=True)  # the branch is kept so downstream/user can merge it


worktrees = WorktreeCoordinator()
