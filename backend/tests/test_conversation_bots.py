import sqlite3
import threading

import pytest

from app.adapters.mock_adapter import MockAdapter
from app.db.bootstrap import bootstrap_database
from app.workflow import repository as repo
from tests.test_workflows import client, edge, node, wait_for_run


def save(client, key, nodes, edges=()):
    response = client.post('/api/workflows', json={'id': key, 'name': key, 'nodes': nodes, 'edges': list(edges)})
    assert response.status_code == 201, response.text
    return response.json()['workflow']


def test_bot_identity_and_launch_reach_only_its_adapter(client, monkeypatch):
    seen = {}
    received = threading.Event()
    original = MockAdapter.stream

    async def record(self, inp, abort_event):
        seen[inp.conversation_id] = inp
        received.set()
        async for event in original(self, inp, abort_event):
            yield event

    monkeypatch.setattr(MockAdapter, 'stream', record)
    agent = {'mode': 'single', 'agentIds': ['ag_frontend']}
    profile = {'purpose': '只检查无障碍设计', 'avatar': 'fox'}
    launch = {'modelId': 'bot-model', 'reasoningEffort': 'high', 'approvalMode': 'auto'}
    bot = client.post('/api/conversations', json={
        **agent, 'title': '审查助手', 'isBot': True, 'botProfile': profile, 'botLaunch': launch,
    }).json()['conversation']
    other = client.post('/api/conversations', json=agent).json()['conversation']
    saved = next(row for row in client.get('/api/conversations').json()['conversations'] if row['id'] == bot['id'])
    assert saved['botProfile'] == profile and saved['approvalMode'] == 'auto'
    for row in (bot, other):
        received.clear()
        result = client.post(f"/api/conversations/{row['id']}/messages", json={'content': 'hello'})
        assert result.status_code == 202 and received.wait(5)
    inp = seen[bot['id']]
    assert profile['purpose'] in inp.system_prompt and bot['title'] in inp.system_prompt
    assert inp.model_id == 'bot-model' and inp.provider_options['reasoningEffort'] == 'high'
    assert profile['purpose'] not in seen[other['id']].system_prompt
    assert seen[other['id']].model_id != 'bot-model'


def test_existing_conversations_remain_ordinary_after_migration():
    db = sqlite3.connect(':memory:')
    bootstrap_database(db)
    db.execute('ALTER TABLE conversations DROP COLUMN is_bot')
    db.execute("""INSERT INTO conversations(id,title,mode,agent_ids,created_at,updated_at)
                  VALUES('old','Old','single','[]',0,0)""")
    bootstrap_database(db)
    bootstrap_database(db)
    assert db.execute("SELECT is_bot FROM conversations WHERE id='old'").fetchone() == (0,)
    db.close()


def test_bot_and_ordinary_conversation_lifecycle(client):
    single = {'mode': 'single', 'agentIds': ['ag_frontend']}
    ordinary = client.post('/api/conversations', json=single).json()['conversation']
    assert not ordinary['isBot']
    bot = client.post('/api/conversations', json={**single, 'isBot': True, 'title': '  Helper  '}).json()['conversation']
    assert bot['isBot'] and bot['title'] == 'Helper' and bot['workflowId'] is None
    assert bot['id'] != ordinary['id'] and bot['workspaceMode'] == 'sandbox'
    path = '/api/conversations/' + bot['id']
    for archived in (True, False):
        updated = client.patch(path, json={'toggleArchive': True}).json()['conversation']
        assert updated['isBot'] and updated['archived'] == archived
    rows = client.get('/api/conversations').json()['conversations']
    assert [row['id'] for row in rows if row['isBot']] == [bot['id']]


@pytest.mark.parametrize('overrides', [
    {'title': '  '}, {'mode': 'group', 'agentIds': ['ag_frontend', 'ag_orchestrator']},
    {'botProfile': {'avatar': 'https://example.org/avatar.svg'}}, {'botLaunch': {'approvalMode': 'bogus'}},
    {'isBot': False, 'botLaunch': {'approvalMode': 'full'}}, {'botProfile': {'purpose': 'a' * 4001}},
    {'workflowId': 'mixed', 'workflowRevision': 0}, {'agentIds': []},
])
def test_reject_invalid_bot(client, overrides):
    body = {'isBot': True, 'title': 'Helper', 'mode': 'single', 'agentIds': ['ag_frontend'], **overrides}
    assert client.post('/api/conversations', json=body).status_code == 400


def test_bot_publishes_nested_graph_without_schedule_and_runs_copy(client, monkeypatch):
    prompts = []
    original = MockAdapter.stream

    async def record(self, inp, abort_event):
        prompts.append(inp.system_prompt)
        async for event in original(self, inp, abort_event):
            yield event

    monkeypatch.setattr(MockAdapter, 'stream', record)
    child = save(client, 'child', [node('agent', 'agent', agentId='ag_frontend', allowTools=False)])
    root = save(client, 'root', [node('start', 'start', triggerType='schedule', cronExpression='0 0 1 1 *'),
                                 node('step', 'sub_workflow', subWorkflowId='child')], [edge('start', 'step')])
    response = client.post('/api/conversations', json={
        'isBot': True, 'title': 'Team', 'workflowId': root['id'], 'workflowRevision': root['revision'],
        'botProfile': {'purpose': 'Review layout regressions'},
    })
    assert response.status_code == 201, response.text
    bot = response.json()['conversation']
    graph = repo.get_workflow(bot['workflowId'])
    assert graph['id'] != root['id'] and bot['agentIds'] == ['ag_frontend']
    start, step = (item['data'] for item in graph['nodes'])
    assert start['triggerType'] == 'manual' and not start.get('cronExpression')
    assert step['subWorkflowId'] != child['id']
    assert repo.get_workflow(root['id'])['nodes'][0]['data']['triggerType'] == 'schedule'
    repo.delete_workflow(root['id'])
    repo.delete_workflow(child['id'])
    result = client.post(f"/api/conversations/{bot['id']}/messages", json={'content': 'test bot'}).json()
    assert result['workflow']['workflowId'] == graph['id']
    wait_for_run(client, graph['id'], result['workflow']['runId'], 'completed')
    assert prompts and all('Review layout regressions' in prompt for prompt in prompts)


def test_bot_publication_is_atomic(client, tmp_path):
    source = save(client, 'source', [node('agent', 'agent', agentId='ag_frontend')])
    empty = save(client, 'empty', [])
    before = repo.list_workflows()
    body = {'isBot': True, 'title': 'Bot', 'workflowId': source['id'], 'workflowRevision': source['revision']}
    for extra, status in [({'workflowRevision': source['revision'] + 1}, 409),
                          ({'boundPath': str(tmp_path / 'missing')}, 400),
                          ({'workflowId': empty['id'], 'workflowRevision': empty['revision']}, 400)]:
        response = client.post('/api/conversations', json={**body, **extra})
        assert response.status_code == status, response.text
    assert repo.list_workflows() == before
    assert not any(row['isBot'] for row in client.get('/api/conversations').json()['conversations'])
