import json
import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from app.adapters import mock_adapter
from app.adapters.mock_adapter import MockAdapter
from app.db.client import close_db, db_tx
from app.main import app
from app.workflow import node_executors
from app.workflow.graph_validator import Graph, Plan
from app.workflow.worktree import WorktreeCoordinator, WorktreeError, branch_name, worktree_root

from tests.test_workflows import edge, node, wait_for_run

SCHEMA = {'type': 'object', 'required': ['n'], 'properties': {'n': {'type': 'integer'}}}


@pytest.fixture
def client(tmp_path, monkeypatch):
    close_db()
    monkeypatch.setenv('AGENTHUB_DATA_DIR', str(tmp_path / 'data'))
    with TestClient(app) as client:
        with db_tx() as db:
            db.execute("UPDATE agents SET adapter_name='mock' WHERE id IN ('ag_frontend','ag_reviewer')")
        yield client


def plan(*nodes, edges=()):
    graph = Graph.model_validate({'nodes': list(nodes), 'edges': list(edges)})
    return Plan(graph, {'ag_frontend', 'ag_reviewer'}, single_node=nodes[0]['id'])


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def make_repo(path):
    path.mkdir()
    git(path, 'init', '-q')
    (path / 'a.txt').write_text('one\n')
    git(path, 'add', '-A')
    git(path, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'init')
    return path


def test_phase2_options_are_validated():
    with pytest.raises(ValueError, match='invalid output schema'):
        plan(node('a', 'agent', agentId='ag_frontend', outputSchema={'type': 'nope'}))
    with pytest.raises(ValueError, match='different available fallback'):
        plan(node('a', 'agent', agentId='ag_frontend', fallbackAgentId='ag_frontend'))
    with pytest.raises(ValueError, match='different available fallback'):
        plan(node('a', 'agent', agentId='ag_frontend', fallbackAgentId='missing'))
    with pytest.raises(ValueError, match='only supports Phase 2'):
        plan(node('a', 'output', workspaceStrategy='worktree'))
    plan(node('a', 'agent', agentId='ag_frontend', fallbackAgentId='ag_reviewer', outputSchema=SCHEMA,
              workspaceStrategy='worktree'))


def test_schema_error_accepts_fenced_json_and_names_the_failing_path():
    assert node_executors.schema_error(SCHEMA, 'ok:\n```json\n{"n": 3}\n```') == (None, {'n': 3})
    error, _ = node_executors.schema_error(SCHEMA, '{"n": "x"}')
    assert error.startswith('n:')
    assert node_executors.schema_error(SCHEMA, 'plain words')[0] == 'Output is not valid JSON'


def test_worktree_isolates_commits_and_keeps_the_branch(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENTHUB_DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.setenv('GIT_CEILING_DIRECTORIES', str(tmp_path))
    repo = make_repo(tmp_path / 'repo')
    coordinator = WorktreeCoordinator()
    import asyncio

    async def scenario():
        one = await coordinator.create('run1', 'one', str(repo))
        two = await coordinator.create('run1', 'two', str(repo))
        assert one['path'] != two['path']
        (tmp_path_of(one) / 'a.txt').write_text('changed\n')
        result = await coordinator.collect(one)
        assert 'a.txt' in result['diffStat'] and '+changed' in result['diff']
        assert (repo / 'a.txt').read_text() == 'one\n' and (tmp_path_of(two) / 'a.txt').read_text() == 'one\n'
        assert (await coordinator.collect(two))['diff'] == ''
        await coordinator.cleanup('run1')

    def tmp_path_of(tree):
        from pathlib import Path
        return Path(tree['path'])

    asyncio.run(scenario())
    assert not worktree_root('run1').exists()
    assert branch_name('run1', 'one') in git(repo, 'branch', '--list')
    monkeypatch.setenv('GIT_DIR', str(tmp_path / 'no-such-git-dir'))  # force "not a repository" deterministically
    with pytest.raises(WorktreeError):
        asyncio.run(coordinator.create('run2', 'x', str(tmp_path)))


def reply_with(monkeypatch, responder):
    script = {'kind': 'text', 'content': ''}

    def pick(prompt):
        return [{**script, 'content': responder(prompt)}]

    monkeypatch.setattr(mock_adapter, '_pick_script', pick)


def test_invalid_json_is_corrected_on_the_same_thread_then_stats_are_reported(client, monkeypatch):
    prompts = []

    def responder(prompt):
        prompts.append(prompt)
        return '{"n": 7}' if 'corrected JSON' in prompt else 'sorry, no json'

    reply_with(monkeypatch, responder)
    workflow = 'wf-schema'
    client.post('/api/workflows', json={'id': workflow, 'name': 'Schema', 'nodes': [
        node('s', 'start'), node('w', 'agent', agentId='ag_frontend', allowTools=False, outputSchema=SCHEMA),
        node('o', 'output')], 'edges': [edge('s', 'w'), edge('w', 'o')]})
    run = client.post(f'/api/workflows/{workflow}/runs', json={'idempotencyKey': 'schema-run'}).json()['runId']
    snapshot = wait_for_run(client, workflow, run, 'completed')
    worker = next(row for row in snapshot['nodeRuns'] if row['node_id'] == 'w')
    output = json.loads(worker['output_json'])
    assert output['json'] == {'n': 7} and output['schemaRetries'] == 1 and len(prompts) == 2
    assert 'sorry, no json' in prompts[1] and 'Original task' in prompts[1]
    assert output['durationMs'] >= 0 and 'w' in snapshot['activeRun']['stats']['nodes']
    assert snapshot['activeRun']['stats']['durationMs'] >= output['durationMs']


def test_workflow_prefers_validated_submission_to_free_text(client, monkeypatch):
    from app.tools.registry import tool_registry
    from app.tools.types import ToolContext

    original = MockAdapter.stream

    async def submit(self, inp, aborted):
        assert "submit_output" in inp.tool_names and "submit_output" in inp.prompt
        ctx = ToolContext(inp.conversation_id, inp.workspace_path, inp.agent_id, inp.run_id, aborted)
        result = await tool_registry.execute("submit_output", {"output": {"n": 19}}, ctx)
        assert result.ok
        async for event in original(self, inp, aborted):
            yield event

    monkeypatch.setattr(MockAdapter, "stream", submit)
    reply_with(monkeypatch, lambda _: "Finished.")
    workflow = "wf-submission"
    client.post("/api/workflows", json={"id": workflow, "name": "Submit", "nodes": [
        node("s", "start"), node("w", "agent", agentId="ag_frontend", allowTools=True, outputSchema=SCHEMA),
        node("o", "output")], "edges": [edge("s", "w"), edge("w", "o")]})
    run = client.post(f"/api/workflows/{workflow}/runs", json={"idempotencyKey": "submit"}).json()["runId"]
    snapshot = wait_for_run(client, workflow, run, "completed")
    output = json.loads(next(row["output_json"] for row in snapshot["nodeRuns"] if row["node_id"] == "w"))
    assert output["json"] == {"n": 19} and output["schemaRetries"] == 0


def test_schema_failure_stops_after_two_corrections(client, monkeypatch):
    calls = []
    reply_with(monkeypatch, lambda prompt: calls.append(prompt) or 'never json')
    workflow = 'wf-schema-fail'
    client.post('/api/workflows', json={'id': workflow, 'name': 'Schema fail', 'nodes': [
        node('s', 'start'), node('w', 'agent', agentId='ag_frontend', allowTools=False, outputSchema=SCHEMA),
        node('o', 'output')], 'edges': [edge('s', 'w'), edge('w', 'o')]})
    run = client.post(f'/api/workflows/{workflow}/runs', json={'idempotencyKey': 'schema-fail'}).json()['runId']
    snapshot = wait_for_run(client, workflow, run, 'paused')
    worker = next(row for row in snapshot['nodeRuns'] if row['node_id'] == 'w')
    assert worker['status'] == 'failed' and 'schema validation after 2' in worker['error']
    assert len(calls) == 3


def test_fallback_agent_takes_over_in_its_own_thread_scope(client, monkeypatch):
    original = MockAdapter.stream

    async def flaky(self, inp, aborted):
        if inp.agent_id == 'ag_frontend':
            raise RuntimeError('primary exploded')
        async for event in original(self, inp, aborted):
            yield event

    monkeypatch.setattr(MockAdapter, 'stream', flaky)
    workflow = 'wf-fallback'
    client.post('/api/workflows', json={'id': workflow, 'name': 'Fallback', 'nodes': [
        node('s', 'start'), node('w', 'agent', agentId='ag_frontend', fallbackAgentId='ag_reviewer', allowTools=False),
        node('o', 'output')], 'edges': [edge('s', 'w'), edge('w', 'o')]})
    run = client.post(f'/api/workflows/{workflow}/runs', json={'idempotencyKey': 'fallback'}).json()['runId']
    snapshot = wait_for_run(client, workflow, run, 'completed')
    worker = next(row for row in snapshot['nodeRuns'] if row['node_id'] == 'w')
    output = json.loads(worker['output_json'])
    assert output['fallback']['from'] == 'ag_frontend' and output['fallback']['to'] == 'ag_reviewer'
    assert worker['agent_id'] == 'ag_reviewer' and 'primary exploded' in output['fallback']['error']
    assert json.loads(worker['input_snapshot_json'])['sessionScopeKey'].endswith(':fallback')


def test_worktree_node_runs_in_a_private_checkout_and_reports_its_branch(client, monkeypatch, tmp_path):
    repo = make_repo(tmp_path / 'project')
    seen = []
    original = MockAdapter.stream

    async def record(self, inp, aborted):
        seen.append(inp.workspace_path)
        (tmp_path / 'noop').write_text('x')
        from pathlib import Path
        (Path(inp.workspace_path) / 'made.txt').write_text('from agent\n')
        async for event in original(self, inp, aborted):
            yield event

    monkeypatch.setattr(MockAdapter, 'stream', record)
    workflow = 'wf-worktree'
    client.post('/api/workflows', json={'id': workflow, 'name': 'Worktree', 'nodes': [
        node('s', 'start'), node('w', 'agent', agentId='ag_frontend', workspaceStrategy='worktree'),
        node('o', 'output')], 'edges': [edge('s', 'w'), edge('w', 'o')]})
    launched = client.post(f'/api/workflows/{workflow}/runs',
                           json={'idempotencyKey': 'wt', 'workspacePath': str(repo)})
    assert launched.status_code == 201, launched.text
    run = launched.json()['runId']
    snapshot = wait_for_run(client, workflow, run, 'completed')
    output = json.loads(next(r for r in snapshot['nodeRuns'] if r['node_id'] == 'w')['output_json'])
    assert seen and seen[0] != str(repo) and 'worktrees' in seen[0].replace('\\', '/')
    assert 'made.txt' in output['diffStat'] and output['branch'] in git(repo, 'branch', '--list')
    assert not (repo / 'made.txt').exists()
    deadline = time.monotonic() + 5
    while worktree_root(run).exists() and time.monotonic() < deadline:
        time.sleep(.05)
    assert not worktree_root(run).exists()


def test_worktree_attempts_are_independent_and_ignore_commit_hooks(tmp_path, monkeypatch):
    import asyncio
    from pathlib import Path

    monkeypatch.setenv('AGENTHUB_DATA_DIR', str(tmp_path / 'data'))
    repo = make_repo(tmp_path / 'repo')
    hook = repo / '.git' / 'hooks' / 'pre-commit'
    hook.write_text('#!/bin/sh\nexit 1\n')
    hook.chmod(0o755)
    coordinator = WorktreeCoordinator()

    async def scenario():
        first = await coordinator.create('run9', 'n', str(repo), 1)
        (Path(first['path']) / 'a.txt').write_text('first\n')
        assert '+first' in (await coordinator.collect(first))['diff']
        second = await coordinator.create('run9', 'n', str(repo), 2)
        assert second['branch'] != first['branch'] and second['path'] != first['path']
        assert (await coordinator.collect(second))['diff'] == ''
        await coordinator.cleanup('run9')

    asyncio.run(scenario())
