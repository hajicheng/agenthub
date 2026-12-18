import asyncio
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from app.adapters.mock_adapter import MockAdapter
from app.db.bootstrap import DDL, PROVIDER_SESSIONS_DDL, bootstrap_database
from app.db.client import close_db, db_tx
from app.config import get_workspaces_root
from app.main import app
from app.workflow.graph_validator import Graph, Plan
from app.workflow.template_eval import evaluate, render, render_prompt
from app.workflow import node_executors, repository, workflow_engine as engine_module, ws_hub


def node(node_id, kind, **data):
    return {'id': node_id, 'position': {'x': 0, 'y': 0}, 'data': {'kind': kind, 'title': node_id, **data}}


def edge(source, target, branch=None):
    return {'id': f'{source}-{target}', 'source': source, 'target': target, 'sourceHandle': branch}


@pytest.fixture
def client(tmp_path, monkeypatch):
    close_db()
    monkeypatch.setenv('AGENTHUB_DATA_DIR', str(tmp_path))
    with TestClient(app) as client:
        with db_tx() as db:
            db.execute("UPDATE agents SET adapter_name='mock' WHERE id='ag_frontend'")
        yield client


def test_existing_database_migrates_native_scope_and_workflow_binding():
    db = sqlite3.connect(':memory:')
    db.execute('PRAGMA foreign_keys=ON')
    for statement in DDL:
        if statement != PROVIDER_SESSIONS_DDL:
            if 'idx_provider_sessions_conv' not in statement:
                db.execute(statement)
        else:
            db.execute(statement.replace("        session_scope_key TEXT NOT NULL DEFAULT 'conversation',\n", '')
                       .replace(', session_scope_key)', ')'))
    bootstrap_database(db)
    db.execute("INSERT INTO conversations(id,title,mode,agent_ids,created_at,updated_at) VALUES('c','Old','single','[]',0,0)")
    db.execute("INSERT INTO provider_instances(id,driver_kind,display_name,created_at,updated_at) VALUES('p','codex','P',0,0)")
    db.execute("""INSERT INTO provider_sessions(id,conversation_id,agent_id,provider_instance_id,driver_kind,
        continuation_key,native_thread_id,workspace_cwd,created_at,updated_at) VALUES('old','c','ag_frontend','p','codex','key','old-thread','path',0,0)""")
    db.execute("INSERT INTO messages(id,conversation_id,role,parts,status,created_at) VALUES('m','c','user','[]','complete',0)")
    db.execute("INSERT INTO workspaces(id,conversation_id,root_path,mode,created_at) VALUES('w','c','path','local',0)")
    db.execute("INSERT INTO agent_runs(id,conversation_id,agent_id,trigger_message_id,status,started_at) VALUES('r','c','ag_frontend','m','complete',0)")
    db.execute('DROP INDEX idx_provider_sessions_conv')
    db.execute('ALTER TABLE provider_sessions RENAME TO existing_sessions')
    db.execute(PROVIDER_SESSIONS_DDL.replace("        session_scope_key TEXT NOT NULL DEFAULT 'conversation',\n", '')
               .replace(', session_scope_key)', ')'))
    columns = ','.join(row[1] for row in db.execute('PRAGMA table_info(provider_sessions)'))
    db.execute(f'INSERT INTO provider_sessions ({columns}) SELECT {columns} FROM existing_sessions')
    db.execute('DROP TABLE existing_sessions')
    db.execute('ALTER TABLE conversations DROP COLUMN workflow_id')
    bootstrap_database(db)
    bootstrap_database(db)
    assert db.execute('SELECT session_scope_key,native_thread_id FROM provider_sessions').fetchone() == ('conversation', 'old-thread')
    fields = columns.split(',', 1)[1]
    db.execute(f'''INSERT INTO provider_sessions ({columns},session_scope_key)
        SELECT 'new',{fields},'wf:r:n' FROM provider_sessions WHERE id='old' ''')
    assert db.execute('SELECT count(*) FROM provider_sessions').fetchone() == (2,)
    assert db.execute('SELECT workflow_id FROM conversations WHERE id=?', ('c',)).fetchone() == (None,)
    for table in ('messages', 'workspaces', 'agent_runs'):
        assert db.execute(f'SELECT count(*) FROM {table} WHERE conversation_id=?', ('c',)).fetchone() == (1,)
    assert not db.execute('PRAGMA foreign_key_check').fetchall()


def test_templates_conditions_and_parallel_thread_reuse():
    assert render("{{skipped.text | default('empty')}} {{step.json.value}}", {'step': {'json': {'value': 4}}}) == 'empty 4'
    assert evaluate('len(input.items) == 2 and input.enabled', {'input': {'items': [1, 2], 'enabled': True}})
    with pytest.raises(ValueError, match='Unsupported'):
        evaluate('__import__("os")', {})
    graph = Graph.model_validate({'nodes': [node('start', 'start'), node('upstream', 'agent', agentId='a'),
        node('left', 'agent', agentId='a', threadMode='reuse', reuseFromNodeId='upstream'),
        node('right', 'agent', agentId='a', threadMode='reuse', reuseFromNodeId='upstream'), node('done', 'output')],
        'edges': [edge('start', 'upstream'), edge('upstream', 'left'), edge('upstream', 'right'), edge('left', 'done'), edge('right', 'done')]})
    with pytest.raises(ValueError, match='Parallel'):
        Plan(graph, {'a'})


def send(socket, method, data, request_id):
    socket.send_json({'type': 'request', 'id': request_id, 'method': method, 'data': data, 'timestamp': 0})
    while True:
        frame = socket.receive_json()
        if frame.get('refId') == request_id:
            return frame


def wait_for_run(client, workflow, run_id, status, *, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snapshot = client.get(f'/api/workflows/{workflow}/snapshot', params={'runId': run_id}).json()
        if snapshot.get('activeRun', {}).get('status') == status:
            return snapshot
        time.sleep(.05)
    pytest.fail(f'Expected {status}, observed {snapshot}')


def test_canvas_revision_replay_and_durable_mock_run(client):
    workflow = 'wf-branch'
    definition = {'id': workflow, 'name': 'Branched mock workflow', 'nodes': [node('initial', 'start'),
        node('check', 'condition', expression='input.enabled == True'), node('left', 'agent', agentId='ag_frontend', allowTools=False),
        node('right', 'agent', agentId='ag_frontend', allowTools=False), node('finish', 'output')],
        'edges': [edge('initial', 'check'), edge('check', 'left', 'true'), edge('check', 'right', 'false'),
                  edge('left', 'finish'), edge('right', 'finish')]}
    response = client.post('/api/workflows', json=definition)
    assert response.status_code == 201, response.text
    with client.websocket_connect(f'/api/ws/workflows/{workflow}') as socket:
        init = send(socket, 'init', {'workflowId': workflow}, 'init')
        assert init['data']['revision'] == 0
        new_node = {**definition['nodes'][0], 'position': {'x': 20, 'y': 40}}
        edit = {'clientOpId': 'edit-first', 'baseRevision': 0,
                'ops': [{'kind': 'node.upsert', 'id': 'initial', 'node': new_node}]}
        assert send(socket, 'element.batch', edit, 'edit')['data']['revision'] == 1
        assert send(socket, 'element.batch', edit, 'retry')['data']['revision'] == 1
        assert send(socket, 'element.batch', {**edit, 'clientOpId': 'other'}, 'conflict')['code'] == 409
        start = {'idempotencyKey': 'run-first', 'input': {'enabled': True, 'text': '你好'}}
        launched = send(socket, 'workflow.run', start, 'run')
        assert launched['code'] == 0, launched
        run_id = launched['data']['runId']
        assert send(socket, 'workflow.run', start, 'run-retry')['data']['runId'] == run_id
        final = wait_for_run(client, workflow, run_id, 'completed')
        nodes = {row['node_id']: row for row in final['nodeRuns']}
        assert nodes['left']['status'] == 'completed' and nodes['right']['status'] == 'skipped'
        assert nodes['finish']['status'] == 'completed'
        assert final['activeRun']['conversationId']
    with client.websocket_connect(f'/api/ws/workflows/{workflow}') as socket:
        reconnected = send(socket, 'init', {'workflowId': workflow}, 'reconnect')
        assert reconnected['data']['activeRun']['runId'] == run_id
        assert reconnected['data']['logs']['left']
        debug = send(socket, 'node.run', {'idempotencyKey': 'debug-first', 'nodeId': 'left', 'runId': run_id}, 'debug')
        assert debug['code'] == 0, debug
        rerun = wait_for_run(client, workflow, run_id, 'paused')
        nodes = {row['node_id']: row for row in rerun['nodeRuns']}
        assert nodes['left']['attempt'] == 2 and nodes['finish']['status'] == 'stale'
        assert send(socket, 'run.control', {'runId': run_id, 'action': 'resume'}, 'resume')['code'] == 0
        resumed = wait_for_run(client, workflow, run_id, 'completed')
        assert next(row for row in resumed['nodeRuns'] if row['node_id'] == 'finish')['attempt'] == 2
    assert client.delete(f'/api/workflows/{workflow}').status_code == 204
    conv = next(row for row in client.get('/api/conversations').json()['conversations']
                if row['id'] == final['activeRun']['conversationId'])
    assert conv['workflowId'] is None


def test_restart_interrupts_unsettled_nodes_and_resume_keeps_checkpoints(tmp_path, monkeypatch):
    close_db()
    monkeypatch.setenv('AGENTHUB_DATA_DIR', str(tmp_path))
    original = MockAdapter.stream
    stall = True

    async def stream(self, inp, aborted):
        if stall:
            await aborted.wait()
            return
        async for event in original(self, inp, aborted):
            yield event

    monkeypatch.setattr(MockAdapter, 'stream', stream)
    workflow = 'wf-recover'
    with TestClient(app) as client:
        with db_tx() as db:
            db.execute("UPDATE agents SET adapter_name='mock' WHERE id='ag_frontend'")
        created = client.post('/api/workflows', json={'id': workflow, 'name': 'Recovery workflow',
            'nodes': [node('start', 'start'), node('work', 'agent', agentId='ag_frontend'), node('done', 'output')],
            'edges': [edge('start', 'work'), edge('work', 'done')]})
        assert created.status_code == 201
        launch = client.post(f'/api/workflows/{workflow}/runs', json={'idempotencyKey': 'recover-first', 'input': {'text': '你好'}})
        run_id = launch.json()['runId']
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            running = client.get(f'/api/workflows/{workflow}/snapshot').json()
            if any(row['node_id'] == 'work' and row['agent_run_id'] for row in running['nodeRuns']):
                break
            time.sleep(.05)
        else:
            pytest.fail('Mock agent did not reach the running state before shutdown')
    stall = False
    with TestClient(app) as client, client.websocket_connect(f'/api/ws/workflows/{workflow}') as socket:
        interrupted = send(socket, 'init', {'workflowId': workflow}, 'recover-init')['data']
        assert interrupted['activeRun']['status'] == 'interrupted'
        assert send(socket, 'run.control', {'runId': run_id, 'action': 'resume'}, 'recover-resume')['code'] == 0
        resumed = wait_for_run(client, workflow, run_id, 'completed')
        attempts = {row['node_id']: row['attempt'] for row in resumed['nodeRuns']}
        assert attempts == {'start': 1, 'work': 2, 'done': 2}


def test_canvas_approval_resumes_a_waiting_node_idempotently(client, monkeypatch):
    original = MockAdapter.stream

    async def ask(self, inp, aborted):
        inp.runtime.signal('workflow-test-question', 'ask_user', {'agentId': inp.agent_id,
            'questions': [{'question': '继续执行？', 'options': [{'label': '继续', 'description': ''}]}]})
        async for event in original(self, inp, aborted):
            yield event

    monkeypatch.setattr(MockAdapter, 'stream', ask)
    workflow = 'wf-approval'
    saved = client.post('/api/workflows', json={'id': workflow, 'name': 'Approval workflow',
        'nodes': [node('start', 'start'), node('work', 'agent', agentId='ag_frontend'), node('done', 'output')],
        'edges': [edge('start', 'work'), edge('work', 'done')]})
    assert saved.status_code == 201
    with client.websocket_connect(f'/api/ws/workflows/{workflow}') as socket:
        assert send(socket, 'init', {'workflowId': workflow}, 'approval-init')['code'] == 0
        launch = send(socket, 'workflow.run', {'idempotencyKey': 'approval-run', 'input': {'text': '你好'}}, 'approval-launch')
        run_id = launch['data']['runId']
        snapshot = wait_for_run(client, workflow, run_id, 'waiting_approval')
        assert len(snapshot['approvals']) == 1
        decision = {'approvalId': snapshot['approvals'][0]['id'], 'idempotencyKey': 'approval-decision',
                    'decision': 'answer', 'answers': {'继续执行？': {'selectedLabels': ['继续']}}}
        assert send(socket, 'approval.respond', decision, 'answer')['code'] == 0
        assert send(socket, 'approval.respond', decision, 'answer-retry')['code'] == 0
        completed = wait_for_run(client, workflow, run_id, 'completed')
        assert not completed['approvals']
        assert next(row for row in completed['nodeRuns'] if row['node_id'] == 'work')['attempt'] == 1


def test_chat_binding_allows_chat_override_and_manual_launch(client):
    workflow = 'wf-chat'
    saved = client.post('/api/workflows', json={'id': workflow, 'name': 'Bound workflow',
        'nodes': [node('start', 'start'), node('done', 'output')], 'edges': [edge('start', 'done')]})
    assert saved.status_code == 201
    created = client.post('/api/conversations', json={'mode': 'single', 'agentIds': ['ag_frontend']})
    assert created.status_code == 201
    conversation_id = created.json()['conversation']['id']
    bound = client.put(f'/api/conversations/{conversation_id}/workflow', json={'workflowId': workflow})
    assert bound.json()['conversation']['workflowId'] == workflow
    normal = client.post(f'/api/conversations/{conversation_id}/messages', json={'content': '你好', 'dispatchMode': 'chat'})
    assert normal.status_code == 202 and normal.json()['runIds']
    assert client.get(f'/api/workflows/{workflow}/snapshot').json()['activeRun'] is None
    launch = client.post(f'/api/workflows/{workflow}/runs', json={
        'idempotencyKey': 'bound-run', 'conversationId': conversation_id, 'input': {'text': 'Explicit run'},
    })
    assert launch.status_code == 201
    run_id = launch.json()['runId']
    assert wait_for_run(client, workflow, run_id, 'completed')['activeRun']['conversationId'] == conversation_id
    with db_tx() as db:
        owned = db.execute('''SELECT w.root_path,r.workspace_path,r.workspace_mode FROM workflow_runs r
            JOIN workspaces w ON w.conversation_id=r.conversation_id WHERE r.id=?''', (run_id,)).fetchone()
        assert owned['root_path'] == owned['workspace_path'] and owned['workspace_mode'] == 'sandbox'


def test_workflow_entry_receives_images(client, monkeypatch):
    received = []
    original = MockAdapter.stream

    async def capture(self, inp, aborted):
        received.append([a.id for a in inp.attachments])
        async for event in original(self, inp, aborted):
            yield event

    monkeypatch.setattr(MockAdapter, 'stream', capture)
    workflow = 'wf-images'
    saved = client.post('/api/workflows', json={'id': workflow, 'name': 'Images',
        'nodes': [node('start', 'start'), node('one', 'agent', agentId='ag_frontend'),
                  node('two', 'agent', agentId='ag_frontend'), node('done', 'output')],
        'edges': [edge('start', 'one'), edge('one', 'two'), edge('two', 'done')]})
    assert saved.status_code == 201
    cid = client.post('/api/conversations', json={'mode': 'single', 'agentIds': ['ag_frontend']}).json()['conversation']['id']
    att = client.post(f'/api/conversations/{cid}/attachments', files={'file': ('a.png', b'png', 'image/png')}).json()['attachment']
    launch = client.post(f'/api/workflows/{workflow}/runs', json={'idempotencyKey': 'images', 'conversationId': cid,
        'input': {'text': 'Look', 'attachmentIds': [att['id']]}})
    wait_for_run(client, workflow, launch.json()['runId'], 'completed')
    assert received == [[att['id']], []]


def test_parallel_write_nodes_share_an_exclusive_workspace_lease(client, monkeypatch):
    original = MockAdapter.stream
    active = peak = 0

    async def measured(self, inp, aborted):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(.05)
            async for event in original(self, inp, aborted):
                yield event
        finally:
            active -= 1

    monkeypatch.setattr(MockAdapter, 'stream', measured)
    workflow = 'wf-workspace-lock'
    saved = client.post('/api/workflows', json={'id': workflow, 'name': 'Writer lock',
        'nodes': [node('start', 'start'), node('one', 'agent', agentId='ag_frontend'),
                  node('two', 'agent', agentId='ag_frontend'), node('done', 'output')],
        'edges': [edge('start', 'one'), edge('start', 'two'), edge('one', 'done'), edge('two', 'done')]})
    assert saved.status_code == 201
    launch = client.post(f'/api/workflows/{workflow}/runs', json={'idempotencyKey': 'writer-lock'})
    assert launch.status_code == 201
    snapshot = wait_for_run(client, workflow, launch.json()['runId'], 'completed')
    workers = [row for row in snapshot['nodeRuns'] if row['node_kind'] == 'agent']
    assert len({row['agent_run_id'] for row in workers}) == 2
    assert peak == 1


def test_active_canvas_routes_streams_without_querying_sqlite(monkeypatch):
    def forbidden():
        pytest.fail('Per-event SQLite lookup in canvas routing')

    monkeypatch.setattr(ws_hub, 'db_read', forbidden)
    routes = {}
    notice = {'type': 'workflow.node.updated', 'workflowId': 'wf', 'runId': 'wr', 'nodeId': 'node', 'attempt': 1,
              'node': {'agent_run_id': 'agent-run', 'status': 'running'}}
    ws_hub._route('wf', notice, routes)
    for i in range(100):
        assert ws_hub._route('wf', {'type': 'part.delta', 'runId': 'im-run', 'messageId': f'im-{i}'}, routes) is None
    method, data = ws_hub._route('wf', {'type': 'part.delta', 'runId': 'agent-run', 'messageId': 'workflow-message'}, routes)
    assert (method, data['runId'], data['nodeId']) == ('node.event', 'wr', 'node')
    ws_hub._route('wf', {**notice, 'node': {**notice['node'], 'status': 'completed'}}, routes)
    assert not routes


def test_concurrent_launch_and_rerun_share_one_idempotent_result(client, monkeypatch):
    workflow = 'wf-idempotent-race'
    saved = client.post('/api/workflows', json={'id': workflow, 'name': 'Idempotency',
        'nodes': [node('start', 'start'), node('done', 'output')], 'edges': [edge('start', 'done')]})
    assert saved.status_code == 201
    engine = engine_module.workflow_engine
    launches = []
    original_plan = engine._plan

    def slow_plan(*args):
        time.sleep(.04)
        return original_plan(*args)

    monkeypatch.setattr(engine, '_plan', slow_plan)
    monkeypatch.setattr(engine, '_launch', lambda run_id, *_: launches.append(run_id))

    def twice(action):
        gate = Barrier(2, timeout=2)

        def invoke():
            gate.wait()
            return action()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(invoke), pool.submit(invoke)
            return first.result(timeout=3), second.result(timeout=3)

    run_id, replay_id = twice(lambda: engine.start(workflow, 'same-launch', {}))
    assert run_id == replay_id and launches == [run_id]
    with db_tx() as db:
        assert db.execute('SELECT COUNT(*) FROM conversations WHERE workflow_id=?', (workflow,)).fetchone()[0] == 1
    assert len(list(get_workspaces_root().iterdir())) == 1
    repository.set_status(run_id, 'completed')
    assert twice(lambda: engine.rerun(workflow, run_id, 'done', 'same-rerun', None)) == (run_id, run_id)
    assert launches == [run_id, run_id]
    assert repository.latest_nodes(run_id)['done']['attempt'] == 2
    with pytest.raises(repository.Conflict):
        engine.rerun(workflow, run_id, 'start', 'same-rerun', None)


def test_failed_standalone_launch_rolls_back_managed_conversation(client, monkeypatch):
    workflow = 'wf-start-rollback'
    client.post('/api/workflows', json={'id': workflow, 'name': 'Rollback',
        'nodes': [node('start', 'start'), node('done', 'output')], 'edges': [edge('start', 'done')]})

    def fail(*args):
        raise ValueError('Injected insert failure')

    monkeypatch.setattr(repository, 'create_run', fail)
    response = client.post(f'/api/workflows/{workflow}/runs', json={'idempotencyKey': 'rollback'})
    assert response.status_code == 422
    assert client.get('/api/conversations').json()['conversations'] == []
    assert list(get_workspaces_root().iterdir()) == []


def test_prompt_with_explicit_references_does_not_append_implicit_context():
    values = {'node-planner': {'text': 'plan'}, 'input': {'text': 'request'}}
    upstream = [{'text': 'plan'}, {'text': 'other context'}]
    assert render_prompt('Read {{node-planner.text}}', values, upstream, values['input']) == 'Read plan'
    assert render_prompt('Read', values, upstream, values['input']) == 'Read\n\nplan\n\nother context'
    assert render_prompt('Read', values, [{'text': 'request'}], values['input']) == 'Read\n\nrequest'
    assert evaluate("nodes['node-planner'].text == 'plan'", {'nodes': {'node-planner': {'text': 'plan'}}})


def test_resume_retries_the_last_unfinished_single_node(client, monkeypatch):
    original = MockAdapter.stream
    fail = True

    async def flaky(self, inp, aborted):
        if fail:
            raise ValueError('Test node failure')
        async for event in original(self, inp, aborted):
            yield event

    monkeypatch.setattr(MockAdapter, 'stream', flaky)
    workflow = 'wf-single-resume'
    client.post('/api/workflows', json={'id': workflow, 'name': 'Debug',
        'nodes': [node('first', 'start'), node('second', 'agent', agentId='ag_frontend')],
        'edges': [edge('first', 'second')]})
    with client.websocket_connect(f'/api/ws/workflows/{workflow}') as socket:
        assert send(socket, 'init', {'workflowId': workflow}, 'init')['code'] == 0
        started = send(socket, 'node.run', {'idempotencyKey': 'debug-A', 'nodeId': 'first'}, 'first')
        run_id = started['data']['runId']
        wait_for_run(client, workflow, run_id, 'completed')
        assert send(socket, 'node.run', {'idempotencyKey': 'debug-B', 'nodeId': 'second', 'runId': run_id}, 'second')['code'] == 0
        wait_for_run(client, workflow, run_id, 'paused')
        fail = False
        assert send(socket, 'run.control', {'action': 'resume', 'runId': run_id}, 'resume')['code'] == 0
        completed = wait_for_run(client, workflow, run_id, 'completed')
        assert {n['node_id']: (n['attempt'], n['status']) for n in completed['nodeRuns']} == {
            'first': (1, 'completed'), 'second': (2, 'completed'),
        }


async def test_abort_cleanup_is_bounded(monkeypatch):
    async def stalled(_):
        await asyncio.Event().wait()

    monkeypatch.setattr(node_executors, 'PHASE_CLEANUP_TIMEOUT_SECONDS', .02)
    monkeypatch.setattr(node_executors.agent_runner, 'wait_for_phase', stalled)
    monkeypatch.setattr(node_executors.agent_runner, 'abort', lambda _: True)
    await asyncio.wait_for(node_executors._abort_and_wait('stalled'), timeout=.25)
