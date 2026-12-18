import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier
from uuid import uuid4

import pytest

from app.adapters.external.adapter import ExternalProviderAdapter
from app.adapters.external.drivers import DRIVERS
from app.adapters.mock_adapter import MockAdapter
from app.config import get_workspaces_root
from app.db.client import db_read, db_tx
from app.routers import conversations
from app.services.hitl_approval import baseline, workflow_approval_mode
from app.services.agent_service import get_agent
from app.tools.registry import _fs_write_handler
from app.tools.types import ToolContext
from app.workflow.graph_validator import Graph, Plan
from app.workflow.triggers import parse_workflow_command

from tests.test_workflows import client, edge, node, send, wait_for_run


def save(client, workflow, nodes, edges=()):
    response = client.post('/api/workflows', json={
        'id': workflow, 'name': workflow, 'nodes': nodes, 'edges': list(edges),
    })
    assert response.status_code == 201, response.text
    return response.json()['workflow']


def launch(client, workflow, token=None, **data):
    response = client.post(f'/api/workflows/{workflow}/runs', json={'idempotencyKey': token or workflow, **data})
    assert response.status_code == 201, response.text
    return response.json()['runId']


def stream_events(inp):
    message_id = inp.external_message_id or f'm_{uuid4().hex}'

    def event(kind, **fields):
        return {
            'type': kind, 'messageId': message_id, 'runId': inp.run_id, 'conversationId': inp.conversation_id,
            'agentId': inp.agent_id, 'timestamp': int(time.time() * 1000), **fields,
        }

    return event


def agent(key, **data):
    return node(key, 'agent', agentId='ag_frontend', **data)


@pytest.mark.parametrize('links', [[], [('a', 'b'), ('b', 'c')], [('a', 'b'), ('a', 'c'), ('b', 'd'), ('c', 'd')]])
def test_agent_only_graph_runs_with_input_and_upstream_artifacts(client, monkeypatch, links):
    prompts = {}
    keys = sorted({'a', *(key for link in links for key in link)})

    async def reply(self, inp, aborted):
        event = stream_events(inp)
        key = inp.session_scope_key.rsplit(':', 1)[-1]
        prompts[key] = inp.prompt
        yield event('message.start')
        yield event('part.start', partIndex=0, part={'type': 'text', 'content': ''})
        yield event('part.delta', partIndex=0, delta={'type': 'text.append', 'text': f'reply-{key}'})
        yield event('part.start', partIndex=1, part={'type': 'artifact_ref', 'artifactId': f'artifact-{key}'})
        yield event('message.end')

    monkeypatch.setattr(MockAdapter, 'stream', reply)
    save(client, 'agent-dag', [agent(key, prompt='' if not links else f'task-{key}') for key in keys],
         [edge(src, dst) for src, dst in links])
    run = launch(client, 'agent-dag', input={'text': 'entry input'})
    snapshot = wait_for_run(client, 'agent-dag', run, 'completed')
    assert all(row['status'] == 'completed' for row in snapshot['nodeRuns'])
    assert prompts['a'] == ('task-a\n\n' if links else '') + 'entry input'
    for src, dst in links:
        assert f'reply-{src}' in prompts[dst]
        assert f'artifact-{src}' in prompts[dst]
        assert 'entry input' not in prompts[dst]


def test_child_agent_graph_aggregates_all_terminal_outputs(client, monkeypatch):
    async def reply(self, inp, aborted):
        event = stream_events(inp)
        key = inp.session_scope_key.rsplit(':', 1)[-1]
        yield event('message.start')
        yield event('part.start', partIndex=0, part={'type': 'text', 'content': f'reply-{key}'})
        yield event('message.end')

    monkeypatch.setattr(MockAdapter, 'stream', reply)
    save(client, 'child-agent', [agent('head'), agent('left'), agent('right')],
         [edge('head', 'left'), edge('head', 'right')])
    save(client, 'parent-agent', [node('sub', 'sub_workflow', subWorkflowId='child-agent')])
    run = launch(client, 'parent-agent')
    snapshot = wait_for_run(client, 'parent-agent', run, 'completed')
    output = json.loads(snapshot['nodeRuns'][0]['output_json'])
    assert output['text'] == 'reply-left\n\nreply-right'


@pytest.mark.parametrize('fields', [
    {'modelId': 'gpt-5'}, {'providerInstanceId': 'pi_1'}, {'providerOptions': {}}, {'approvalMode': 'ask'},
])
def test_only_agent_nodes_accept_overrides(fields):
    graph = Graph.model_validate({'nodes': [node('out', 'output', **fields)]})
    with pytest.raises(ValueError, match='provider overrides on Agent nodes'):
        Plan(graph, set())


@pytest.mark.parametrize('config', [
    {str(i): 'a' for i in range(17)}, {'a' * 129: 'b'}, {'a': 'b' * 129},
])
def test_acp_config_limits(config):
    with pytest.raises(ValueError, match='acpConfig'):
        Graph.model_validate({'nodes': [agent('a', providerOptions={'acpConfig': config})]})


@pytest.mark.parametrize(('command', 'target', 'task'), [
    ('检查部署结果', 'bound', '检查部署结果'),
    ('分析登录超时', 'bound', '分析登录超时'),
    ('分析 登录超时', 'bound', '分析 登录超时'),
    ('Review the login issue', 'bound', 'Review the login issue'),
    ('Review', 'bound', 'Review'),
    ('"登录失败" 请排查原因', 'bound', '"登录失败" 请排查原因'),
    ('"登录 -- 失败" 请排查原因', 'bound', '"登录 -- 失败" 请排查原因'),
    ('"Revi" the login issue', 'bound', '"Revi" the login issue'),
    ('"review" the login issue', 'review-flow', 'the login issue'),
    ('"Review" -- the login issue', 'Review', 'the login issue'),
    ('review-flow -- check the tests', 'review-flow', 'check the tests'),
])
def test_bound_workflow_command_parsing(monkeypatch, command, target, task):
    monkeypatch.setattr('app.workflow.triggers.repo.list_workflows', lambda: [
        {'id': 'review-flow', 'name': 'Review'}, {'id': 'analysis-flow', 'name': '分析'},
    ])
    assert parse_workflow_command(f'/workflow {command}', bound_workflow_id='bound') == {
        'target': target, 'inputText': task,
    }


def test_bound_conversation_uses_slash_task_and_allows_explicit_workflow_targets(client):
    primary = save(client, 'bound-workflow', [agent('a')])
    alternate = save(client, 'other-workflow', [agent('other')])
    created = client.post('/api/conversations', json={'workflowId': primary['id']})
    assert created.status_code == 201, created.text
    conversation = created.json()['conversation']
    assert conversation['agentIds'] == ['ag_frontend']
    endpoint = f"/api/conversations/{conversation['id']}/messages"

    task = '"Login failed" on the payment page\nSummarize the findings.'
    response = client.post(endpoint, json={'content': f'/workflow {task}'})
    result = response.json()['workflow']
    assert result['workflowId'] == primary['id']
    snapshot = wait_for_run(client, primary['id'], result['runId'], 'completed')
    assert snapshot['activeRun']['conversationId'] == conversation['id']
    assert json.loads(snapshot['nodeRuns'][0]['input_snapshot_json'])['input']['text'] == task

    response = client.post(endpoint, json={'content': '/workflow other-workflow -- check the tests'})
    result = response.json()['workflow']
    assert result['workflowId'] == alternate['id']
    snapshot = wait_for_run(client, alternate['id'], result['runId'], 'completed')
    assert json.loads(snapshot['nodeRuns'][0]['input_snapshot_json'])['input']['text'] == 'check the tests'

    missing = client.post(endpoint, json={'content': '/workflow missing-workflow -- check'})
    assert missing.json()['workflow']['kind'] == 'not_found'


def test_message_dispatch_defaults_and_conflicts(client):
    save(client, 'dispatch', [agent('a')])
    cid = client.post('/api/conversations', json={'mode': 'single', 'agentIds': ['ag_frontend']}).json()['conversation']['id']
    url = f'/api/conversations/{cid}'
    for mode in ('invalid', 'workflow', []):
        assert client.post(url + '/messages', json={'content': 'test', 'dispatchMode': mode}).status_code == 400
    client.put(url + '/workflow', json={'workflowId': 'dispatch'}).raise_for_status()
    deploy = client.post(url + '/messages', json={'content': '/deploy'}).json()
    assert 'deploy' in deploy
    first = client.post(url + '/messages', json={'content': 'first'})
    assert first.status_code == 202 and first.json()['runIds'] == []
    run = first.json()['workflow']['runId']
    wait_for_run(client, 'dispatch', run, 'completed')
    with db_tx() as db:
        row = db.execute('SELECT * FROM workflow_runs WHERE id=?', (run,)).fetchone()
        assert row['trigger_type'] == 'message'
        assert row['idempotency_key'] == 'msg:' + first.json()['messageId']
        assert json.loads(row['input_json'])['text'] == 'first'
        db.execute("UPDATE workflow_runs SET status='running' WHERE id=?", (run,))
    conflict = client.post(url + '/messages', json={'content': 'duplicate'})
    assert conflict.status_code == 409
    with db_tx() as db:
        assert db.execute("SELECT COUNT(*) FROM messages WHERE conversation_id=? AND role='user'", (cid,)).fetchone()[0] == 2
        db.execute("UPDATE workflow_runs SET status='completed' WHERE id=?", (run,))
    upload = client.post(url + '/attachments', files={'file': ('spec.md', b'test', 'text/markdown')})
    attachment = upload.raise_for_status().json()['attachment']['id']
    result = client.post(url + '/messages', json={
        'content': ' ', 'dispatchMode': 'workflow', 'attachmentIds': [attachment, 'missing'],
        'parentMessageId': first.json()['messageId'],
    }).raise_for_status().json()
    run = result['workflow']['runId']
    wait_for_run(client, 'dispatch', run, 'completed')
    with db_read() as db:
        payload = json.loads(db.execute('SELECT input_json FROM workflow_runs WHERE id=?', (run,)).fetchone()[0])
    assert payload == {'text': '请处理以下附件：spec.md', 'attachmentIds': [attachment],
                       'parentMessageId': first.json()['messageId'], 'triggerMessageId': result['messageId']}


def test_concurrent_dispatch_commits_one_message_and_run(client, monkeypatch):
    from app.services.conversation_service import send_message
    from app.workflow.workflow_engine import workflow_engine

    save(client, 'race', [agent('a')])
    cid = client.post('/api/conversations', json={'workflowId': 'race'}).json()['conversation']['id']
    barrier = Barrier(2, timeout=5)
    start = workflow_engine.start

    def concurrent_start(*args, **kwargs):
        barrier.wait()
        return start(*args, **kwargs)

    def submit(text):
        try:
            return asyncio.run(send_message(conversation_id=cid, content=text))
        except RuntimeError as exc:
            assert '正在运行的编排' in str(exc)
            return None

    monkeypatch.setattr(workflow_engine, 'start', concurrent_start)
    monkeypatch.setattr(workflow_engine, '_launch', lambda *args: None)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, ['first', 'second']))
    assert results.count(None) == 1
    winner = next(result for result in results if result)
    run_id = winner['workflow']['runId']
    with db_read() as db:
        assert [r[0] for r in db.execute("SELECT id FROM messages WHERE conversation_id=? AND role='user'", (cid,))] == [winner['messageId']]
        assert [r[0] for r in db.execute('SELECT id FROM workflow_runs WHERE conversation_id=?', (cid,))] == [run_id]
    url = f'/api/workflows/runs/{run_id}/control'
    assert client.post(url, json={'action': 'resume'}).status_code == 422
    assert client.post(url, json={'action': 'cancel'}).status_code == 202
    assert client.post(url, json={'action': 'cancel'}).status_code == 409
    assert client.post('/api/workflows/runs/missing/control', json={'action': 'cancel'}).status_code == 404


def test_failed_dispatch_rolls_back_trigger_and_run(client, monkeypatch):
    from app.workflow import repository

    save(client, 'rollback-message', [agent('a')])
    cid = client.post('/api/conversations', json={'workflowId': 'rollback-message'}).json()['conversation']['id']
    create_run = repository.create_run

    def fail_after_insert(db, *args, **kwargs):
        create_run(db, *args, **kwargs)
        assert db.in_transaction
        assert db.execute("SELECT 1 FROM messages WHERE conversation_id=? AND role='user'", (cid,)).fetchone()
        raise ValueError('failed to prepare node')

    monkeypatch.setattr(repository, 'create_run', fail_after_insert)
    response = client.post(f'/api/conversations/{cid}/messages', json={'content': 'rollback'})
    assert response.status_code == 400 and 'failed to prepare node' in response.text
    with db_read() as db:
        assert not db.execute('SELECT 1 FROM messages WHERE conversation_id=?', (cid,)).fetchone()
        assert not db.execute('SELECT 1 FROM workflow_runs WHERE conversation_id=?', (cid,)).fetchone()


def test_bound_chat_keeps_mode_on_edit_and_blocks_default_workflow(client, monkeypatch):
    from app.runner.agent_runner import agent_runner

    save(client, 'chat-mode', [agent('a')])
    cid = client.post('/api/conversations', json={'workflowId': 'chat-mode'}).json()['conversation']['id']
    url = f'/api/conversations/{cid}/messages'
    monkeypatch.setattr(agent_runner, '_schedule', lambda row: None)
    sent = client.post(url, json={'dispatchMode': 'chat', 'content': 'chat'}).json()
    blocked = client.post(url, json={'content': 'workflow'})
    assert blocked.status_code == 409 and '普通对话' in blocked.text
    with db_tx() as db:
        db.execute("UPDATE agent_runs SET state='completed',status='complete' WHERE id=?", (sent['runIds'][0],))
    result = client.post(f"/api/messages/{sent['messageId']}/edit", json={
        'conversationId': cid, 'content': 'edited',
    }).raise_for_status().json()
    assert result['runIds'] and result['workflow'] is None


def test_external_group_dispatch_and_edit_without_orchestrator(client, monkeypatch):
    async def reply(*args, **kwargs):
        return {'text': 'ok', 'artifactIds': []}

    monkeypatch.setattr('app.workflow.workflow_engine.execute_agent', reply)
    nodes = []
    for kind in ('codex', 'claude-code-cli'):
        instance = client.post('/api/providers/instances', json={'driverKind': kind, 'displayName': kind}).raise_for_status().json()['instance']
        aid = client.post(f"/api/providers/{instance['id']}/ensure-agent").json()['agent']['id']
        nodes.append(node(kind, 'agent', agentId=aid))
    save(client, 'external-group', nodes)
    conv = client.post('/api/conversations', json={'workflowId': 'external-group'}).raise_for_status().json()['conversation']
    # New groups get a lead automatically. Simulate a pre-existing external-only roster.
    with db_tx() as db:
        db.execute('UPDATE conversations SET agent_ids=? WHERE id=?',
                   (json.dumps([n['data']['agentId'] for n in nodes]), conv['id']))
    chat = client.post(f"/api/conversations/{conv['id']}/messages", json={'content': 'chat', 'dispatchMode': 'chat'})
    assert chat.status_code == 400 and 'Orchestrator' in chat.text
    sent = client.post(f"/api/conversations/{conv['id']}/messages", json={'content': 'first'}).raise_for_status().json()
    wait_for_run(client, 'external-group', sent['workflow']['runId'], 'completed')
    edited = client.post(f"/api/messages/{sent['messageId']}/edit", json={'conversationId': conv['id'], 'content': 'second'})
    result = edited.raise_for_status().json()
    assert result['runIds'] == [] and result['messages'] == [result['workflow']['message']]
    wait_for_run(client, 'external-group', result['workflow']['runId'], 'completed')


def test_default_duplicate_and_create_conversation(client):
    source = '/api/workflows/global-agent'
    workflow = save(client, 'global-agent', [agent('a'), node('b', 'agent', agentId='ag_reviewer')],
                    [edge('a', 'b')])
    assert workflow['isDefault'] is False
    assert client.get('/api/settings').json()['settings']['defaultWorkflowId'] is None
    assert client.patch('/api/settings', json={'defaultWorkflowId': 'missing'}).status_code == 400
    assert client.patch('/api/settings', json={'defaultWorkflowId': workflow['id']}).status_code == 200
    assert client.put(f'{source}/default').json() == {'defaultWorkflowId': workflow['id']}
    assert client.get('/api/workflows').json()['workflows'][0]['isDefault'] is True
    with client.websocket_connect(f'/api/ws/workflows/{workflow["id"]}') as socket:
        frame = send(socket, 'init', {'workflowId': workflow['id']}, 'init')
        assert frame['data']['defaultWorkflowId'] == workflow['id']
        assert frame['data']['workflow']['isDefault'] is True

    response = client.post('/api/conversations', json={'workflowId': workflow['id']})
    assert response.status_code == 201, response.text
    conv = response.json()['conversation']
    assert conv['mode'] == 'group'
    assert set(conv['agentIds']) >= {'ag_frontend', 'ag_reviewer'}
    assert conv['workflowId'] == workflow['id']
    ordinary = client.post('/api/conversations', json={'mode': 'single', 'agentIds': ['ag_frontend']})
    assert ordinary.json()['conversation']['workflowId'] is None
    client.post(f'{source}/webhook-token').raise_for_status()
    with db_tx() as db:
        db.execute("UPDATE workflows SET last_scheduled_at=10 WHERE id='global-agent'")
    assert client.post(f'{source}/duplicate', json={'bindConversationId': 'missing'}).status_code == 404
    assert len(client.get('/api/workflows').json()['workflows']) == 1
    assert client.post(f'{source}/duplicate', json={'name': '   '}).status_code == 422
    copy = client.post(f'{source}/duplicate', json={'name': ' Copy ', 'bindConversationId': conv['id']})
    assert copy.status_code == 201, copy.text
    cloned = copy.json()['workflow']
    assert cloned['nodes'] == workflow['nodes'] and cloned['edges'] == workflow['edges']
    assert cloned['webhookToken'] is cloned['lastScheduledAt'] is None
    assert cloned['name'] == 'Copy' and cloned['isDefault'] is False
    conversations = client.get('/api/conversations').json()['conversations']
    assert next(c for c in conversations if c['id'] == conv['id'])['workflowId'] == cloned['id']
    assert client.delete('/api/workflows/default').json() == {'defaultWorkflowId': None}
    client.put(f'{source}/default').raise_for_status()
    assert client.delete(source).status_code == 204
    assert client.get('/api/settings').json()['settings']['defaultWorkflowId'] is None


def test_bound_and_standalone_runs_preserve_the_same_custom_orchestrator(client):
    with db_tx() as db:
        db.execute("UPDATE agents SET is_orchestrator=1, adapter_name='mock' WHERE id='ag_reviewer'")
    save(client, 'custom-lead', [agent('worker'), node('lead', 'agent', agentId='ag_reviewer')],
         [edge('worker', 'lead')])
    bound = client.post('/api/conversations', json={'workflowId': 'custom-lead'})
    assert bound.status_code == 201, bound.text
    run_id = launch(client, 'custom-lead')
    snapshot = wait_for_run(client, 'custom-lead', run_id, 'completed')
    conversations_by_id = {row['id']: row for row in client.get('/api/conversations').json()['conversations']}
    standalone = conversations_by_id[snapshot['activeRun']['conversationId']]
    assert standalone['agentIds'] == bound.json()['conversation']['agentIds'] == ['ag_frontend', 'ag_reviewer']


def test_conversation_commit_failure_removes_empty_workspace(client, monkeypatch):
    save(client, 'rollback-conversation', [agent('a')])
    root = get_workspaces_root()
    before = set(root.iterdir()) if root.exists() else set()

    @contextmanager
    def fail_commit():
        with db_tx() as conn:
            yield conn
            raise RuntimeError('simulated commit failure')

    monkeypatch.setattr(conversations, 'db_tx', fail_commit)
    response = client.post('/api/conversations', json={'workflowId': 'rollback-conversation'})
    assert response.status_code == 400
    assert set(root.iterdir()) == before
    assert client.get('/api/conversations').json()['conversations'] == []


def test_blank_runtime_overrides_are_omitted_from_attempt(client):
    save(client, 'blank-overrides', [agent('a', modelId='   ',
                                          providerOptions={'reasoningEffort': '', 'interactionMode': '  ', 'acpConfig': {}})])
    run_id = launch(client, 'blank-overrides')
    snapshot = wait_for_run(client, 'blank-overrides', run_id, 'completed')
    inputs = json.loads(snapshot['nodeRuns'][0]['input_snapshot_json'])
    assert 'modelId' not in inputs
    assert 'providerOptions' not in inputs


def test_provider_catalog_and_ensure_agent_are_consistent(client):
    instance = client.post('/api/providers/instances', json={'driverKind': 'codex', 'displayName': 'Codex Local',
                                                             'apiKey': 'test-secret'}).json()['instance']
    disabled = client.post('/api/providers/instances', json={'driverKind': 'pi', 'displayName': 'Disabled',
                                                             'enabled': False}).json()['instance']
    assert client.post(f"/api/providers/{disabled['id']}/ensure-agent").status_code == 409
    catalog = client.get('/api/providers').json()['externalCatalog']
    assert [(item['providerInstanceId'], item['agentId']) for item in catalog] == [(instance['id'], None)]
    url = f"/api/providers/{instance['id']}/ensure-agent"
    with ThreadPoolExecutor(max_workers=2) as executor:
        agents = list(executor.map(lambda _: client.post(url).raise_for_status().json()['agent'], range(2)))
    assert agents[0]['id'] == agents[1]['id'] and agents[0]['adapterName'] == 'external'
    assert agents[0]['providerInstanceId'] == instance['id']
    assert 'apiKey' not in agents[0]
    save(client, 'catalog-graph', [])
    with client.websocket_connect('/api/ws/workflows/catalog-graph') as socket:
        info = send(socket, 'init', {'workflowId': 'catalog-graph'}, 'init')['data']
    assert info['externalCatalog'] == client.get('/api/providers').json()['externalCatalog']
    assert info['externalCatalog'][0]['agentId'] == agents[0]['id']
    assert 'test-secret' not in json.dumps(info)


def test_node_runtime_overrides_are_isolated_and_fallback_inherits_its_defaults(client, monkeypatch):
    instance = client.post('/api/providers/instances', json={'driverKind': 'codex', 'displayName': 'Replay'}).json()['instance']
    primary = client.post(f"/api/providers/{instance['id']}/ensure-agent").json()['agent']['id']
    fallback = client.post('/api/agents', json={
        'name': 'Fallback', 'description': 'Fallback', 'systemPrompt': 'Fallback',
        'adapterName': 'external', 'providerInstanceId': instance['id'], 'modelId': 'fallback-base',
        'providerOptions': {'reasoningEffort': 'medium'},
    }).json()['agent']['id']
    with db_tx() as db:
        db.execute('UPDATE agents SET model_id=?,provider_options_json=? WHERE id=?',
                   ('primary-base', json.dumps({'acpConfig': {'base': 'on', 'shared': 'original'}}), primary))

    class DriverClient:
        def __init__(self):
            self.reader = asyncio.get_running_loop().create_future()
            self.file_changes = {}
            self.requests = {}

        async def close(self):
            self.reader.cancel()

    async def open_driver(*args):
        return DriverClient()

    monkeypatch.setattr(DRIVERS['codex'], 'open', open_driver)
    seen = {}
    authorized = []

    async def reply(self, inp, aborted):
        event = stream_events(inp)
        key = inp.session_scope_key.rsplit(':', 1)[-1]
        captured = seen.setdefault(inp.conversation_id, [])
        captured.append((key, inp.model_id, inp.provider_options, inp.approval_mode,
                         inp.external_session.identity, inp.workspace_path, inp.external_session.native_thread))
        if 'trigger fallback' in inp.prompt and inp.agent_id == primary:
            args = {'path': 'example.txt', 'content': 'never written by this test'}
            authorized.append(await inp.mcp_server.authorize('fs_write', args, 'check-mode') == args)
            raise RuntimeError('driver rejected node')
        yield event('message.start')
        yield event('provider.session.bound', nativeThreadId=f'thread-{uuid4().hex}',
                    providerInstanceId=instance['id'], driverKind='codex')
        yield event('part.start', partIndex=0, part={'type': 'text', 'content': 'ok'})
        yield event('message.end')

    monkeypatch.setattr(ExternalProviderAdapter, 'stream', reply)
    save(client, 'external-dag', [
        node('a', 'agent', agentId=primary, providerInstanceId=instance['id'], modelId='gpt-5',
             providerOptions={'reasoningEffort': 'low', 'acpConfig': {'shared': 'new'}}, approvalMode='auto'),
        node('b', 'agent', agentId=primary, modelId='gpt-5', threadMode='reuse', reuseFromNodeId='a',
             providerOptions={'reasoningEffort': 'high'}),
        node('c', 'agent', agentId=primary, fallbackAgentId=fallback, prompt='trigger fallback',
             modelId='gpt-5', providerOptions={'reasoningEffort': 'high'}, approvalMode='full'),
    ], [edge('a', 'b'), edge('b', 'c')])

    def create_and_launch(i):
        conv = client.post('/api/conversations', json={'workflowId': 'external-dag', 'agentIds': []})
        conv_id = conv.raise_for_status().json()['conversation']['id']
        return conv_id, launch(client, 'external-dag', token=f'external-{i}', conversationId=conv_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        runs = list(executor.map(create_and_launch, range(2)))
    for cid, run in runs:
        snapshot = wait_for_run(client, 'external-dag', run, 'completed')
        records = seen[cid]
        assert [record[1] for record in records] == ['gpt-5', 'gpt-5', 'gpt-5', 'fallback-base']
        assert [record[2]['reasoningEffort'] for record in records] == ['low', 'high', 'high', 'medium']
        assert [record[3] for record in records] == ['auto', 'ask', 'full', 'ask']
        assert records[0][2]['acpConfig'] == {'base': 'on', 'shared': 'new'}
        assert records[0][0] == records[1][0] and records[0][4] != records[1][4]
        assert records[1][6] is None
        attempt = next(row for row in snapshot['nodeRuns'] if row['node_id'] == 'c')
        assert not {'modelId', 'providerOptions', 'approvalMode'} & json.loads(attempt['input_snapshot_json']).keys()
    assert authorized == [True, True]
    assert get_agent(primary)['modelId'] == 'primary-base'
    assert get_agent(primary)['providerOptions']['acpConfig']['shared'] == 'original'
    assert len({seen[cid][0][5] for cid, _ in runs}) == 2
    with db_read() as db:
        rows = db.execute('SELECT conversation_id,native_thread_id,session_scope_key FROM provider_sessions').fetchall()
    assert {row['conversation_id'] for row in rows} == {cid for cid, _ in runs}
    assert len({row['native_thread_id'] for row in rows}) == len({row['session_scope_key'] for row in rows}) == 4


async def test_worktree_approval_uses_checkout_paths_and_parent_policy(client, tmp_path):
    save(client, 'worktree-approval', [agent('a')])
    run_id = launch(client, 'worktree-approval')
    snapshot = wait_for_run(client, 'worktree-approval', run_id, 'completed')
    attempt = snapshot['nodeRuns'][0]
    conversation_id = snapshot['activeRun']['conversationId']
    checkout = tmp_path / 'checkout'
    checkout.mkdir()
    target = checkout / 'example.txt'
    target.write_text('checkout contents', encoding='utf-8')
    with db_tx() as db:
        db.execute('UPDATE workflow_node_runs SET worktree_path=? WHERE id=?', (str(checkout), attempt['id']))

    _, label, _, preview = baseline(conversation_id, 'fs_write', {'path': str(target), 'content': 'edit'},
                                    run_id=attempt['agent_run_id'])
    assert label == 'example.txt'
    assert preview['oldContent'] == 'checkout contents'
    assert preview['workspaceMode'] == 'sandbox'
    ctx = ToolContext(conversation_id, str(checkout), 'ag_frontend', attempt['agent_run_id'],
                      asyncio.Event(), approval_checked=True)
    result = await _fs_write_handler({'path': 'example.txt', 'content': 'edited checkout'}, ctx)
    assert result.ok
    assert target.read_text(encoding='utf-8') == 'edited checkout'
    assert not (get_workspaces_root() / conversation_id / 'example.txt').exists()
    assert workflow_approval_mode('full', 'sandbox', worktree=True) == 'auto'
    assert workflow_approval_mode('full', 'local', worktree=True) == 'full'
