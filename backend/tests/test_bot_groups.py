import json
import time

from app.db.client import db_read
from app.workflow import repository as repo
from tests.test_conversation_bots import save
from tests.test_workflows import client, edge, node, wait_for_run


def bot(client, name, **kwargs):
    response = client.post('/api/conversations', json={
        'title': name, 'isBot': True, 'botProfile': {'purpose': 'Role ' + name},
        **(kwargs or {'mode': 'single', 'agentIds': ['ag_frontend']}),
    })
    assert response.status_code == 201, response.text
    return response.json()['conversation']['id']


def group(client, ids, default=None):
    response = client.post('/api/conversations/bot-groups', json={
        'title': 'Team', 'botIds': ids, 'defaultBotId': default,
    })
    assert response.status_code == 201, response.text
    return response.json()['conversation']['id']


def test_same_agent_members_and_mentions(client):
    a, b = bot(client, 'Alice'), bot(client, 'Bob')
    team = group(client, [a, b], a)
    path = f'/api/conversations/{team}/messages'
    assert client.post(path, json={'content': '@unknown test'}).status_code == 400
    for content, expected in [('hi', [a]), ('@Bob hi', [b]), ('@everyone hi', [a, b]),
                              ('@Alice @Bob @Bob hi', [a, b])]:
        response = client.post(path, json={'content': content})
        assert response.status_code == 202, response.text
        ids = response.json()['runIds']
        assert len(ids) == len(expected)
        for _ in range(150):
            with db_read() as db:
                rows = db.execute('SELECT bot_id,bot_name FROM messages WHERE conversation_id=? AND status=? '
                                  'AND run_id IN (' + ','.join('?' for _ in ids) + ')',
                                  (team, 'complete', *ids)).fetchall()
            if len(rows) >= len(ids):
                break
            time.sleep(.05)
        assert {r[0] for r in rows} == set(expected)
        assert all(r[1] == ('Alice' if r[0] == a else 'Bob') for r in rows)
    for selection in ([a, a], [a, team], [a, 'not-a-bot']):
        assert client.post('/api/conversations/bot-groups', json={
            'title': 'No', 'botIds': selection}).status_code == 400


def test_single_and_group_workflow_nodes(client):
    first = bot(client, 'Writer')
    second = bot(client, 'Editor')
    child = save(client, 'inner', [node('step', 'agent', agentId='ag_frontend', allowTools=False)])
    third = bot(client, 'Review', workflowId='inner', workflowRevision=child['revision'])
    team = group(client, [first, second, third])
    save(client, 'outer', [node('one', 'bot', botId=first), node('team', 'bot', botId=team),
                           node('out', 'output')], [edge('one', 'team'), edge('team', 'out')])
    response = client.post('/api/workflows/outer/runs', json={
        'idempotencyKey': 'group-test', 'input': {'text': 'hello'}})
    run_id = response.json()['runId']
    wait_for_run(client, 'outer', run_id, 'completed', timeout=20)
    ctx = json.loads(repo.read_run(run_id)['context_json'])
    assert [m['id'] for m in ctx['one']['json']['members']] == [first]
    assert [m['id'] for m in ctx['team']['json']['members']] == [first, second, third]
    assert all(f'[{name}]' in ctx['out']['text'] for name in ('Writer', 'Editor', 'Review'))


def test_group_scopes_and_history(client, monkeypatch):
    from app.adapters.mock_adapter import MockAdapter
    from app.services.conversation_context import build_history_for

    calls = []
    original = MockAdapter.stream

    async def record(self, inp, abort_event):
        calls.append(inp)
        async for event in original(self, inp, abort_event):
            yield event

    monkeypatch.setattr(MockAdapter, 'stream', record)
    a, b = [bot(client, name, mode='single', agentIds=['ag_frontend'], botLaunch={
        'modelId': name + '-model', 'reasoningEffort': 'high'}) for name in ['Alice', 'Bob']]
    team = group(client, [a, b])
    path = f'/api/conversations/{team}/messages'
    assert client.post(path, json={'content': 'hello', 'mentionedAgentIds': ['ag_frontend']}).status_code == 400
    res = client.post(path, json={'content': 'hello'})
    assert res.status_code == 202 and len(res.json()['runIds']) == 2
    for _ in range(150):
        messages = client.get(path).json()['messages']
        if len(messages) == 3 and all(m['status'] == 'complete' for m in messages):
            break
        time.sleep(.05)
    assert {c.session_scope_key for c in calls} == {f'bot:{a}', f'bot:{b}'}
    assert {c.model_id for c in calls} == {'Alice-model', 'Bob-model'}
    assert all('Role ' + c.model_id.split('-')[0] in c.system_prompt for c in calls)
    assert sum(m['role'] == 'user' for m in messages) == 1
    history = build_history_for(conversation_id=team, current_agent_id='ag_frontend', current_bot_id=a)
    assert sum(m['role'] == 'assistant' for m in history) == 1
    assert any(m['role'] == 'user' and '[Bob]' in m['content'] for m in history)


def test_quoted_mentions_are_not_recipients():
    from app.services.bot_groups import audience

    members = [{'name': 'Alice', 'id': 'a'}, {'name': 'Bob', 'id': 'b'}]
    config = {'members': members, 'defaultBotId': 'a'}
    for content in ['<quoted_selection>@Bob</quoted_selection>', 'name@Bob', '`@Bob`', '> @Bob']:
        assert audience(config, content) == members[:1]
    assert audience(config, '@所有人') == members


def test_unavailable_workflow_member_does_not_partially_dispatch(client):
    a = bot(client, 'Writer')
    graph = save(client, 'review', [node('step', 'agent', agentId='ag_frontend')])
    b = bot(client, 'Reviewer', workflowId='review', workflowRevision=graph['revision'])
    team = group(client, [a, b])
    conversations = client.get('/api/conversations').json()['conversations']
    repo.delete_workflow(next(c['workflowId'] for c in conversations if c['id'] == b))
    path = f'/api/conversations/{team}/messages'
    assert client.post(path, json={'content': 'hello'}).status_code == 400
    assert client.get(path).json()['messages'] == []
