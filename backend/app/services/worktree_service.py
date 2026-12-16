"""Git worktree isolation for workflow nodes and delegated tasks."""
import asyncio
import re
import shutil
import subprocess
import time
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


def task_path(conversation_id: str, task_id: str) -> Path:
    if any(not value or '..' in value or value == '.' for value in (conversation_id, task_id)):
        raise WorktreeError('Invalid checkout identifier')
    return worktree_root('delegated') / _safe(conversation_id) / _safe(task_id)


def patch(repo: str, base: str, head: str) -> str:
    return _git(repo, 'diff', '--no-ext-diff', '--no-textconv', base, head, '--')


def branch_name(run_id: str, node_id: str, attempt: int = 1) -> str:
    return f'agenthub/wf-{_safe(run_id)}-{_safe(node_id)}-a{attempt}'


class WorktreeCoordinator:
    """Creates, snapshots and reclaims one worktree per (run, node). Blocking git calls run in a thread."""

    def __init__(self):
        self.locks: dict[str, asyncio.Lock] = {}

    def _lock(self, repo: str) -> asyncio.Lock:
        # `git worktree add` mutates shared repo metadata; serialize per repository.
        return self.locks.setdefault(str(Path(repo).resolve()).casefold(), asyncio.Lock())

    async def create(self, run_id: str, node_id: str, repo_cwd: str, attempt: int = 1) -> dict:
        # One checkout and branch per attempt: a rerun starts from the current HEAD, never from stale commits.
        path = worktree_root(run_id) / f'{_safe(node_id)}-a{attempt}'
        branch = branch_name(run_id, node_id, attempt)
        async with self._lock(repo_cwd):
            return await asyncio.to_thread(self._create, repo_cwd, path, branch)

    async def create_for_task(self, conversation_id: str, task_id: str, repo_cwd: str,
                              base_ref: str | None = None) -> dict:
        path = task_path(conversation_id, task_id)
        branch = f'agenthub/task-{_safe(task_id)}'
        async with self._lock(repo_cwd):
            creating = asyncio.create_task(asyncio.to_thread(self._create, repo_cwd, path, branch, base_ref or 'HEAD'))
            try:
                return await asyncio.shield(creating)
            except asyncio.CancelledError:
                tree = await creating
                await asyncio.to_thread(_git, tree['repo'], 'worktree', 'remove', '--force', tree['path'])
                raise

    @staticmethod
    def _create(repo_cwd: str, path: Path, branch: str, ref: str | None = None) -> dict:
        if not is_git_repo(repo_cwd):
            raise WorktreeError('Worktree isolation requires a Git repository workspace')
        top = Path(_git(repo_cwd, 'rev-parse', '--show-toplevel').strip())
        if ref is not None:
            if top.resolve() != Path(repo_cwd).resolve():
                raise WorktreeError('Worktree isolation requires a Git repository workspace')
            if ref.startswith('-') or '\0' in ref:
                raise WorktreeError('Invalid worktreeBaseRef')
            try:
                _git(top, 'check-ref-format', 'refs/heads/' + ref)
                base = _git(top, 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}').strip()
            except WorktreeError as exc:
                raise WorktreeError('Invalid worktreeBaseRef or missing local commit') from exc
            if not path.resolve().is_relative_to(get_data_dir() / 'worktrees' / 'delegated'):
                raise WorktreeError('Invalid delegated checkout path')
            if path.exists():
                raise WorktreeError('Delegated checkout already exists')
        if path.exists():  # same attempt re-entered: reuse its checkout
            return {'path': str(path), 'branch': branch, 'repo': str(top),
                    'base': _git(top, 'merge-base', branch, 'HEAD').strip()}
        path.parent.mkdir(parents=True, exist_ok=True)
        if ref is None:
            base = _git(top, 'rev-parse', 'HEAD').strip()
        _git(top, 'worktree', 'prune')  # drop metadata left by a crashed earlier checkout
        _git(top, 'worktree', 'add', '-b' if ref else '-B', branch, str(path), base)
        return {'path': str(path), 'branch': branch, 'repo': str(top), 'base': base}

    async def collect(self, tree: dict) -> dict:
        return await asyncio.to_thread(self._collect, tree)

    @staticmethod
    def _collect(tree: dict) -> dict:
        path = tree['path']
        if _git(path, 'symbolic-ref', '--short', 'HEAD').strip() != tree['branch']:
            raise WorktreeError('Checkout branch changed before collection')
        _git(path, 'add', '-A')
        if _git(path, 'status', '--porcelain').strip():
            _git(path, '-c', 'user.name=AgentHub', '-c', 'user.email=agenthub@localhost', '-c',
                 'commit.gpgsign=false', 'commit', '-q', '--no-verify', '-m',
                 f"agenthub snapshot {tree['branch']}")
        base = tree['base']
        head = _git(path, 'rev-parse', 'HEAD').strip()
        diff = patch(path, base, head).encode('utf-8')
        files = _git(path, 'diff', '--name-only', '-z', base, head, '--').rstrip('\0')
        result = {
            'branch': tree['branch'], 'commit': head, 'baseCommit': base,
            'diffStat': _git(path, 'diff', '--stat', base, head, '--').strip(),
            'changedFiles': files.split('\0') if files else [],
            'diff': diff[:DIFF_LIMIT].decode('utf-8', 'ignore'), 'diffTruncated': len(diff) > DIFF_LIMIT,
        }

        if tree['branch'].startswith('agenthub/task-'):
            result['repo'] = tree['repo']
        return result

    async def cleanup_path(self, path: str) -> None:
        root = (get_data_dir() / 'worktrees' / 'delegated').resolve()
        checkout = Path(path)
        if checkout.resolve().parent.parent != root or checkout.is_symlink():
            raise WorktreeError('Invalid delegated checkout path')
        if not checkout.exists():
            return
        if await asyncio.to_thread(_git, path, 'status', '--porcelain'):
            raise WorktreeError('Checkout has uncommitted changes after collection')
        repo = await asyncio.to_thread(_git, path, 'rev-parse', '--path-format=absolute', '--git-common-dir')
        top = Path(repo.strip()).parent
        async with self._lock(str(top)):
            for attempt in range(4):
                try:
                    await asyncio.to_thread(_git, top, 'worktree', 'remove', '--force', path)
                    return
                except WorktreeError:
                    if attempt == 3:
                        raise
                    await asyncio.sleep(0.15 * (2 ** attempt))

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
