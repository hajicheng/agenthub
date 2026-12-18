import json

import pytest

from app.db.client import db_read, db_tx
from app.runner.agent_runner import agent_runner
from tests.test_workflows import client, node, wait_for_run


@pytest.fixture
def agents(client, monkeypatch):
    def finish(row):
        with db_tx() as db:
            db.execute("UPDATE agent_runs SET status='complete',state='completed' WHERE id=?", (row['id'],))

    monkeypatch.setattr(agent_runner, '_schedule', finish)
    with db_tx() as db:
        for key, name in [('ag_pm', 'Claude'), ('ag_frontend', 'Claude Code'), ('ag_reviewer', 'Codex')]:
            db.execute('UPDATE agents SET name=? WHERE id=?', (name, key))


def check_run(result, expected, mentions):
    with db_read() as db:
        run = db.execute('SELECT * FROM agent_runs WHERE id=?', (result['runIds'][0],)).fetchone()
        assert run['agent_id'] == expected
        message = db.execute('SELECT * FROM messages WHERE id=?', (run['trigger_message_id'],)).fetchone()
        assert json.loads(message['mentioned_agent_ids']) == mentions


def test_group_mentions_and_validation(client, agents):
    conv = client.post('/api/conversations', json={
        'mode': 'group', 'agentIds': ['ag_orchestrator', 'ag_frontend', 'ag_pm'],
    }).json()['conversation']
    url = f"/api/conversations/{conv['id']}/messages"
    for invalid in [None, 'ag_pm', [1], ['ag_pm', 'missing']]:
        assert client.post(url, json={'content': 'invalid', 'mentionedAgentIds': invalid}).status_code == 400
    with db_read() as db:
        assert not db.execute('SELECT 1 FROM messages WHERE conversation_id=?', (conv['id'],)).fetchone()
    result = client.post(url, json={'content': '请 @claude CODE，检查 @Codex @Claude Code'}).json()
    check_run(result, 'ag_frontend', ['ag_frontend', 'ag_reviewer'])
    result = client.post(url, json={'content': 'test@codex.dev @CodexExtra'}).json()
    check_run(result, 'ag_orchestrator', [])
    result = client.post(url, json={'content': '@Claude', 'mentionedAgentIds': ['ag_reviewer', 'ag_pm', 'ag_reviewer']}).json()
    check_run(result, 'ag_reviewer', ['ag_reviewer', 'ag_pm'])
    assert client.get('/api/conversations').json()['conversations'][0]['agentIds'] == conv['agentIds']


def test_bound_mention_edit_regenerate_and_recovery(client, agents):
    workflow = 'wf-mention'
    client.post('/api/workflows', json={
        'id': workflow, 'name': workflow, 'nodes': [node('a', 'start'), node('b', 'output')],
        'edges': [{'id': 'ab', 'source': 'a', 'target': 'b'}],
    }).raise_for_status()
    cid = client.post('/api/conversations', json={'mode': 'single', 'agentIds': ['ag_frontend']}).json()['conversation']['id']
    url = f'/api/conversations/{cid}'
    client.put(url + '/workflow', json={'workflowId': workflow}).raise_for_status()
    sent = client.post(url + '/messages', json={'content': '@Codex 帮忙', 'dispatchMode': 'workflow'}).json()
    check_run(sent, 'ag_reviewer', ['ag_reviewer'])
    check_run(client.post(url + '/regenerate').json(), 'ag_reviewer', ['ag_reviewer'])
    edited = client.post(f"/api/messages/{sent['messageId']}/edit", json={
        'conversationId': cid, 'content': '@Claude Code change',
    }).json()
    check_run(edited, 'ag_frontend', ['ag_frontend'])
    result = client.post(f"/api/messages/{edited['newMessage']['id']}/edit", json={
        'conversationId': cid, 'content': 'normal',
    }).json()
    wait_for_run(client, workflow, result['workflow']['runId'], 'completed')
    sent = client.post(url + '/messages', json={'content': 'direct', 'mentionedAgentIds': ['ag_reviewer']}).json()
    check_run(sent, 'ag_reviewer', ['ag_reviewer'])
    for text in ['normal', '/workflow wf-mention -- @Codex task']:
        result = client.post(url + '/messages', json={'content': text}).json()
        wait_for_run(client, workflow, result['workflow']['runId'], 'completed')
