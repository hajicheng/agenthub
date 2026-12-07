import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.adapters import mock_adapter
from app.db.client import close_db, db_tx
from app.main import app
from app.workflow.cron import CronSchedule
from app.workflow.graph_validator import Graph, Plan
from app.workflow.triggers import workflow_scheduler

from tests.test_workflows import edge, node, send, wait_for_run


@pytest.fixture
def client(tmp_path, monkeypatch):
    close_db()
    monkeypatch.setenv('AGENTHUB_DATA_DIR', str(tmp_path / 'data'))
    with TestClient(app) as client:
        with db_tx() as db:
            db.execute("UPDATE agents SET adapter_name='mock' WHERE id IN ('ag_frontend','ag_reviewer')")
        yield client


def test_cron_parser_matches_and_computes_next_minute():
    sched = CronSchedule('*/15 9-17 * * 1-5')
    assert sched.matches(datetime(2026, 12, 7, 9, 30))   # Monday 09:30
    assert not sched.matches(datetime(2026, 12, 7, 9, 31))
    assert not sched.matches(datetime(2026, 12, 6, 9, 30))  # Sunday
    assert sched.next_after(datetime(2026, 12, 7, 9, 30)) == datetime(2026, 12, 7, 9, 45)
    # Standard Vixie offset step `5/10` -> 5, 15, 25, 35, 45, 55
    offset_step = CronSchedule('5/10 * * * *')
    assert offset_step.minutes == {5, 15, 25, 35, 45, 55}
    with pytest.raises(ValueError):
        CronSchedule('bad cron')
    with pytest.raises(ValueError):
        CronSchedule('60 * * * *')


def test_phase3_graph_validation_covers_loops_gates_scripts_and_subworkflow_cycles():
    # Uncontrolled cycle without loop repeat handle is rejected
    with pytest.raises(ValueError, match='uncontrolled cycle'):
        Plan(Graph.model_validate({
            'nodes': [node('s', 'start'), node('a', 'script', command='echo 1'),
                      node('b', 'script', command='echo 2'), node('o', 'output')],
            'edges': [edge('s', 'a'), edge('a', 'b'), edge('b', 'a'), edge('b', 'o')],
        }), {'ag_frontend'})

    # Valid loop back-edge passes
    Plan(Graph.model_validate({
        'nodes': [node('s', 'start'), node('code', 'agent', agentId='ag_frontend', allowTools=False),
                  node('test', 'script', command='echo ok'),
                  node('chk', 'loop', expression="nodes['test'].json.exitCode != 0", maxIterations=3),
                  node('o', 'output')],
        'edges': [edge('s', 'code'), edge('code', 'test'), edge('test', 'chk'),
                  edge('chk', 'code', 'repeat'), edge('chk', 'o', 'exit')],
    }), {'ag_frontend'})

    # Choice human_gate requires >= 2 unique options
    with pytest.raises(ValueError, match='at least 2 unique options'):
        Plan(Graph.model_validate({
            'nodes': [node('s', 'start'),
                      node('g', 'human_gate', gateMode='choice', gateOptions=[{'label': 'OnlyOne'}]),
                      node('o', 'output')],
            'edges': [edge('s', 'g'), edge('g', 'o')],
        }), set())

    # Sub-workflow recursion cycle A -> B -> A is caught statically
    defs = {
        'wf-a': {'id': 'wf-a', 'nodes': [node('s', 'start'), node('sub', 'sub_workflow', subWorkflowId='wf-b'), node('o', 'output')],
                 'edges': [edge('s', 'sub'), edge('sub', 'o')]},
        'wf-b': {'id': 'wf-b', 'nodes': [node('s', 'start'), node('sub', 'sub_workflow', subWorkflowId='wf-a'), node('o', 'output')],
                 'edges': [edge('s', 'sub'), edge('sub', 'o')]},
    }
    with pytest.raises(ValueError, match='Recursive sub-workflow cycle'):
        Plan(Graph.model_validate(defs['wf-a']), set(), workflow_id='wf-a', workflow_loader=defs.__getitem__)


def test_human_gate_approve_and_choice_branching(client):
    workflow = 'wf-human-choice'
    saved = client.post('/api/workflows', json={
        'id': workflow,
        'name': 'Human choice gate',
        'nodes': [
            node('start', 'start'),
            node('gate', 'human_gate', gateMode='choice', gatePrompt='选择发布通道：{{start.text}}',
                 gateOptions=[{'label': 'Canary'}, {'label': 'Full'}]),
            node('canary', 'script', command='echo canary-selected'),
            node('full', 'script', command='echo full-selected'),
            node('done', 'output'),
        ],
        'edges': [
            edge('start', 'gate'),
            edge('gate', 'canary', 'Canary'),
            edge('gate', 'full', 'Full'),
            edge('canary', 'done'),
            edge('full', 'done'),
        ],
    })
    assert saved.status_code == 201, saved.text
    with client.websocket_connect(f'/api/ws/workflows/{workflow}') as socket:
        assert send(socket, 'init', {'workflowId': workflow}, 'init')['code'] == 0
        launched = send(socket, 'workflow.run', {'idempotencyKey': 'gate-run-1', 'input': {'text': 'v1.2'}}, 'run')
        run_id = launched['data']['runId']
        waiting = wait_for_run(client, workflow, run_id, 'waiting_approval')
        assert len(waiting['approvals']) == 1
        gate = waiting['approvals'][0]
        assert gate['kind'] == 'human_gate' and 'v1.2' in gate['prompt']
        question = gate['questions'][0]['question']
        decision = {
            'approvalId': gate['id'],
            'idempotencyKey': 'gate-answer-1',
            'decision': 'answer',
            'answers': {question: {'selectedLabels': ['Canary'], 'freeformNote': '灰度先行'}},
        }
        assert send(socket, 'approval.respond', decision, 'ans-1')['code'] == 0
        # Idempotent replay of same idempotencyKey succeeds
        assert send(socket, 'approval.respond', decision, 'ans-retry')['code'] == 0
        done = wait_for_run(client, workflow, run_id, 'completed')
        by_id = {r['node_id']: r for r in done['nodeRuns']}
        assert by_id['canary']['status'] == 'completed'
        assert by_id['full']['status'] == 'skipped'
        assert 'canary-selected' in json.loads(by_id['done']['output_json'])['text']


def test_script_sandbox_blocks_escape_and_loop_iterates_until_passing(client, monkeypatch):
    # 1) Sandbox escape in script node fails cleanly
    bad_wf = 'wf-script-escape'
    client.post('/api/workflows', json={
        'id': bad_wf,
        'name': 'Sandbox escape test',
        'nodes': [node('s', 'start'), node('sh', 'script', command='cat ../secret.txt'), node('o', 'output')],
        'edges': [edge('s', 'sh'), edge('sh', 'o')],
    })
    bad_run = client.post(f'/api/workflows/{bad_wf}/runs', json={'idempotencyKey': 'escape-1'}).json()['runId']
    paused = wait_for_run(client, bad_wf, bad_run, 'paused')
    sh_node = next(r for r in paused['nodeRuns'] if r['node_id'] == 'sh')
    assert sh_node['status'] == 'failed' and 'sandbox' in (sh_node['error'] or '').lower()

    # 2) Loop node: code -> script test -> loop (iterates twice until counter file exists, capped by maxIterations)
    calls = 0

    def responder(_prompt):
        nonlocal calls
        calls += 1
        return f'coding round {calls}'

    monkeypatch.setattr(mock_adapter, '_pick_script', lambda p: [{'kind': 'text', 'content': responder(p)}])

    loop_wf = 'wf-code-test-loop'
    # PowerShell/POSIX portable python one-liner writing attempt count and exiting 1 on first run, 0 on second
    py_cmd = 'python -c "import pathlib,sys; p=pathlib.Path(\'count.txt\'); n=int(p.read_text())+1 if p.exists() else 1; p.write_text(str(n)); print(\'attempt\', n); sys.exit(0 if n>=2 else 1)"'
    res = client.post('/api/workflows', json={
        'id': loop_wf,
        'name': 'Code test repair loop',
        'nodes': [
            node('s', 'start'),
            node('code', 'agent', agentId='ag_frontend', allowTools=False),
            node('test', 'script', command=py_cmd, failOnNonZero=False),
            node('loop', 'loop', expression="nodes['test'].json.exitCode != 0", maxIterations=4),
            node('out', 'output'),
        ],
        'edges': [
            edge('s', 'code'),
            edge('code', 'test'),
            edge('test', 'loop'),
            edge('loop', 'code', 'repeat'),
            edge('loop', 'out', 'exit'),
        ],
    })
    assert res.status_code == 201, res.text
    loop_run = client.post(f'/api/workflows/{loop_wf}/runs', json={'idempotencyKey': 'loop-run-1'}).json()['runId']
    completed = wait_for_run(client, loop_wf, loop_run, 'completed', timeout=15)
    by_id = {r['node_id']: r for r in completed['nodeRuns']}
    assert by_id['code']['attempt'] == 2
    assert by_id['test']['attempt'] == 2
    assert by_id['loop']['attempt'] == 2
    loop_out = json.loads(by_id['loop']['output_json'])
    assert loop_out['branch'] == 'exit' and loop_out['iteration'] == 2


def test_sub_workflow_executes_child_and_bubbles_output(client):
    child_id = 'wf-child'
    assert client.post('/api/workflows', json={
        'id': child_id,
        'name': 'Child workflow',
        'nodes': [
            node('cs', 'start'),
            node('cscript', 'script', command='python -c "import sys; print(\'child-ok:\', sys.argv[1])" {{cs.text}}'),
            node('co', 'output', outputType='message'),
        ],
        'edges': [edge('cs', 'cscript'), edge('cscript', 'co')],
    }).status_code == 201

    parent_id = 'wf-parent'
    assert client.post('/api/workflows', json={
        'id': parent_id,
        'name': 'Parent workflow',
        'nodes': [
            node('ps', 'start'),
            node('call', 'sub_workflow', subWorkflowId=child_id, subWorkflowInput='{{ps.text}}'),
            node('po', 'output', outputType='message'),
        ],
        'edges': [edge('ps', 'call'), edge('call', 'po')],
    }).status_code == 201

    run_id = client.post(f'/api/workflows/{parent_id}/runs',
                         json={'idempotencyKey': 'parent-1', 'input': {'text': 'hello-sub'}}).json()['runId']
    done = wait_for_run(client, parent_id, run_id, 'completed')
    by_id = {r['node_id']: r for r in done['nodeRuns']}
    sub_out = json.loads(by_id['call']['output_json'])
    assert sub_out['subWorkflowId'] == child_id and sub_out['subWorkflowRunId'].startswith('wr_')
    assert 'child-ok: hello-sub' in sub_out['text']
    assert 'child-ok: hello-sub' in json.loads(by_id['po']['output_json'])['text']


def test_cron_webhook_and_chat_slash_workflow_triggers(client):
    wf_id = 'wf-triggers'
    assert client.post('/api/workflows', json={
        'id': wf_id,
        'name': 'Daily Digest',
        'nodes': [
            node('s', 'start', triggerType='schedule', cronExpression='30 9 * * *'),
            node('o', 'output', outputType='message', prompt='digest:{{s.text}}'),
        ],
        'edges': [edge('s', 'o')],
    }).status_code == 201

    # 1) Cron tick fires once for that minute and deduplicates repeat ticks in the same minute
    fired = client.portal.call(workflow_scheduler.tick, datetime(2026, 12, 7, 9, 30, 12))
    assert len(fired) == 1
    assert client.portal.call(workflow_scheduler.tick, datetime(2026, 12, 7, 9, 30, 45)) == []
    wait_for_run(client, wf_id, fired[0], 'completed')

    # 2) Webhook rejects missing/wrong token, succeeds with issued token, and stops after revoke
    assert client.post(f'/api/workflows/{wf_id}/webhook', json={'text': 'unauth'}).status_code == 401
    tok = client.post(f'/api/workflows/{wf_id}/webhook-token').json()['webhookToken']
    wh = client.post(f'/api/workflows/{wf_id}/webhook',
                     headers={'X-Webhook-Token': tok, 'X-Idempotency-Key': 'wh-1'},
                     json={'text': 'from-hook'})
    assert wh.status_code == 201
    wh_retry = client.post(f'/api/workflows/{wf_id}/webhook',
                           headers={'X-Webhook-Token': tok, 'X-Idempotency-Key': 'wh-1'},
                           json={'text': 'from-hook'})
    assert wh_retry.json()['runId'] == wh.json()['runId']
    done_wh = wait_for_run(client, wf_id, wh.json()['runId'], 'completed')
    out_node = next(r for r in done_wh['nodeRuns'] if r['node_id'] == 'o')
    assert json.loads(out_node['output_json'])['text'] == 'digest:from-hook'
    assert client.delete(f'/api/workflows/{wf_id}/webhook-token').status_code == 204
    assert client.post(f'/api/workflows/{wf_id}/webhook', headers={'X-Webhook-Token': tok}).status_code == 401

    # 3) IM group/single chat `/workflow Daily Digest <input>` triggers the workflow directly
    conv = client.post('/api/conversations', json={
        'mode': 'group',
        'agentIds': ['ag_orchestrator', 'ag_frontend'],
        'title': 'Dev room',
    }).json()['conversation']
    msg = client.post(f"/api/conversations/{conv['id']}/messages",
                      json={'content': '/workflow Daily Digest morning-sync'})
    assert msg.status_code == 202, msg.text
    body = msg.json()
    assert body['workflow']['kind'] == 'started'
    chat_run_id = body['workflow']['runId']
    done_chat = wait_for_run(client, wf_id, chat_run_id, 'completed')
    assert done_chat['activeRun']['conversationId'] == conv['id']


def test_script_shell_escaping_neutralizes_command_injection_and_rejects_quoted_templates(client):
    from app.workflow.template_eval import render_shell_command

    values = {'input': {'text': "safe; echo PWNED; $(whoami) & 'quote'"}}
    win_cmd = render_shell_command('echo {{input.text}}', values, windows=True)
    posix_cmd = render_shell_command('echo {{input.text}}', values, windows=False)
    assert win_cmd == "echo 'safe; echo PWNED; $(whoami) & ''quote'''"
    assert posix_cmd == "echo 'safe; echo PWNED; $(whoami) & '\"'\"'quote'\"'\"''"
    with pytest.raises(ValueError, match='Do not wrap'):
        render_shell_command('echo "{{input.text}}"', values, windows=True)

    # End-to-end: malicious input with `;` and `$()` is received literally as argv[1] and never executed
    wf_id = 'wf-script-escape-arg'
    assert client.post('/api/workflows', json={
        'id': wf_id,
        'name': 'Safe script interpolation',
        'nodes': [
            node('s', 'start'),
            node('sh', 'script', command='python -c "import os,sys; print(\'ARG=\'+sys.argv[1]); print(\'ENV=\'+os.environ[\'WORKFLOW_INPUT_TEXT\'])" {{s.text}}'),
            node('o', 'output', outputType='message'),
        ],
        'edges': [edge('s', 'sh'), edge('sh', 'o')],
    }).status_code == 201
    attack = "hello; touch pwned.txt; $(echo BAD) & 'single'"
    run_id = client.post(f'/api/workflows/{wf_id}/runs',
                         json={'idempotencyKey': 'inj-1', 'input': {'text': attack}}).json()['runId']
    done = wait_for_run(client, wf_id, run_id, 'completed')
    sh_out = json.loads(next(r for r in done['nodeRuns'] if r['node_id'] == 'sh')['output_json'])
    assert f'ARG={attack}' in sh_out['stdout']
    assert f'ENV={attack}' in sh_out['stdout']


def test_loop_iteration_survives_failure_resume_without_short_circuiting(client, monkeypatch):
    from app.adapters.mock_adapter import MockAdapter

    original = MockAdapter.stream
    fail_once = {'armed': False}

    async def flaky(self, inp, aborted):
        if fail_once['armed']:
            fail_once['armed'] = False
            raise RuntimeError('transient failure on iteration 2')
        async for event in original(self, inp, aborted):
            yield event

    monkeypatch.setattr(MockAdapter, 'stream', flaky)
    wf_id = 'wf-loop-resume'
    # Succeeds only when counter reaches 3; we inject a transient agent failure on round 2 then resume
    py_cmd = (
        'python -c "import pathlib,sys; p=pathlib.Path(\'iter.txt\'); '
        'n=int(p.read_text())+1 if p.exists() else 1; p.write_text(str(n)); '
        'sys.exit(0 if n>=3 else 1)"'
    )
    # Fail right on round 2 when code node runs the second time
    calls = {'n': 0}

    async def fail_on_second_round(self, inp, aborted):
        calls['n'] += 1
        if calls['n'] == 2:
            raise RuntimeError('transient round-2 crash')
        async for event in original(self, inp, aborted):
            yield event

    monkeypatch.setattr(MockAdapter, 'stream', fail_on_second_round)
    assert client.post('/api/workflows', json={
        'id': wf_id,
        'name': 'Loop resume test',
        'nodes': [
            node('s', 'start'),
            node('code', 'agent', agentId='ag_frontend', allowTools=False),
            node('test', 'script', command=py_cmd, failOnNonZero=False),
            node('loop', 'loop', expression="nodes['test'].json.exitCode != 0", maxIterations=3),
            node('o', 'output', outputType='message'),
        ],
        'edges': [
            edge('s', 'code'),
            edge('code', 'test'),
            edge('test', 'loop'),
            edge('loop', 'code', 'repeat'),
            edge('loop', 'o', 'exit'),
        ],
    }).status_code == 201

    with client.websocket_connect(f'/api/ws/workflows/{wf_id}') as socket:
        send(socket, 'init', {'workflowId': wf_id}, 'init')
        run_id = send(socket, 'workflow.run', {'idempotencyKey': 'lr-1'}, 'run')['data']['runId']
        wait_for_run(client, wf_id, run_id, 'paused')
        assert send(socket, 'run.control', {'runId': run_id, 'action': 'resume'}, 'res')['code'] == 0
        done = wait_for_run(client, wf_id, run_id, 'completed', timeout=15)
        by_id = {r['node_id']: r for r in done['nodeRuns']}
        loop_out = json.loads(by_id['loop']['output_json'])
        # Despite loop node having attempt==4 due to resume, logical iteration reached full 3 rounds!
        assert by_id['loop']['attempt'] == 4
        assert loop_out['iteration'] == 3 and loop_out['branch'] == 'exit'


def test_sub_workflow_bubbles_gate_approval_to_parent_canvas_and_cancelled_gate_rejects_resolve(client):
    from app.workflow import repository as repo

    child_id = 'wf-sub-gated'
    assert client.post('/api/workflows', json={
        'id': child_id,
        'name': 'Gated child',
        'nodes': [
            node('cs', 'start'),
            node('cgate', 'human_gate', gateMode='approve', gatePrompt='Approve child deploy?'),
            node('co', 'output', outputType='message', prompt='child-approved:{{cgate.text}}'),
        ],
        'edges': [edge('cs', 'cgate'), edge('cgate', 'co', 'approve')],
    }).status_code == 201

    parent_id = 'wf-parent-gated'
    assert client.post('/api/workflows', json={
        'id': parent_id,
        'name': 'Parent of gated child',
        'nodes': [
            node('ps', 'start'),
            node('sub', 'sub_workflow', subWorkflowId=child_id),
            node('po', 'output', outputType='message'),
        ],
        'edges': [edge('ps', 'sub'), edge('sub', 'po')],
    }).status_code == 201

    with client.websocket_connect(f'/api/ws/workflows/{parent_id}') as socket:
        send(socket, 'init', {'workflowId': parent_id}, 'init')
        run_id = send(socket, 'workflow.run', {'idempotencyKey': 'pg-1'}, 'run')['data']['runId']
        # Parent run itself transitions to waiting_approval and exposes child's human_gate in snapshot!
        waiting = wait_for_run(client, parent_id, run_id, 'waiting_approval')
        assert len(waiting['approvals']) == 1
        gate = waiting['approvals'][0]
        assert gate['kind'] == 'human_gate'
        resp = send(socket, 'approval.respond', {
            'approvalId': gate['id'],
            'idempotencyKey': 'pg-approve-1',
            'decision': 'approve',
            'note': 'LGTM-from-parent',
        }, 'approve')
        assert resp['code'] == 0, resp
        done = wait_for_run(client, parent_id, run_id, 'completed')
        out_text = json.loads(next(r for r in done['nodeRuns'] if r['node_id'] == 'po')['output_json'])['text']
        assert 'child-approved:LGTM-from-parent' in out_text

    # Cancelled run's gate cannot be resurrected back to running
    with client.websocket_connect(f'/api/ws/workflows/{child_id}') as socket:
        send(socket, 'init', {'workflowId': child_id}, 'init-c')
        c_run = send(socket, 'workflow.run', {'idempotencyKey': 'cg-cancel-1'}, 'run-c')['data']['runId']
        snap = wait_for_run(client, child_id, c_run, 'waiting_approval')
        gate_id = snap['approvals'][0]['id']
        assert send(socket, 'run.control', {'runId': c_run, 'action': 'cancel'}, 'cancel-c')['code'] == 0
        wait_for_run(client, child_id, c_run, 'cancelled')
        with pytest.raises(repo.Conflict):
            repo.resolve_gate(child_id, gate_id, 'late-click', {'decision': 'approve', 'note': None})


def test_webhook_size_cap_cross_workflow_idempotency_cron_overlap_and_single_chat_mode(client):
    for wid in ('wf-hook-1', 'wf-hook-2'):
        assert client.post('/api/workflows', json={
            'id': wid,
            'name': f'Hook {wid}',
            'nodes': [
                node('s', 'start', triggerType='schedule', cronExpression='* * * * *'),
                node('g', 'human_gate', gateMode='approve', gatePrompt='hold'),
                node('o', 'output', outputType='message'),
            ],
            'edges': [edge('s', 'g'), edge('g', 'o', 'approve')],
        }).status_code == 201

    tok1 = client.post('/api/workflows/wf-hook-1/webhook-token').json()['webhookToken']
    tok2 = client.post('/api/workflows/wf-hook-2/webhook-token').json()['webhookToken']

    # Unauthenticated oversized payload is rejected with 401 BEFORE 413 body read; authenticated oversized -> 413
    big = b'{"x":"' + (b'a' * (1024 * 1024 + 64)) + b'"}'
    assert client.post('/api/workflows/wf-hook-1/webhook', content=big).status_code == 401
    assert client.post('/api/workflows/wf-hook-1/webhook', content=big,
                       headers={'X-Webhook-Token': tok1}).status_code == 413

    # Same external X-Idempotency-Key across two different workflows succeeds independently (no 409 collision)
    r1 = client.post('/api/workflows/wf-hook-1/webhook', json={'text': 'ev'},
                     headers={'X-Webhook-Token': tok1, 'X-Idempotency-Key': 'delivery-uuid-1'})
    r2 = client.post('/api/workflows/wf-hook-2/webhook', json={'text': 'ev'},
                     headers={'X-Webhook-Token': tok2, 'X-Idempotency-Key': 'delivery-uuid-1'})
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.json()['runId'] != r2.json()['runId']
    wait_for_run(client, 'wf-hook-1', r1.json()['runId'], 'waiting_approval')
    wait_for_run(client, 'wf-hook-2', r2.json()['runId'], 'waiting_approval')

    # Cron overlap protection: first tick launches scheduled run (which pauses on human_gate); next minute skips overlap!
    sched_runs_1 = client.portal.call(workflow_scheduler.tick, datetime(2026, 12, 7, 10, 0, 5))
    assert len(sched_runs_1) == 2
    sched_runs_2 = client.portal.call(workflow_scheduler.tick, datetime(2026, 12, 7, 10, 1, 5))
    assert sched_runs_2 == []

    # Running `/workflow` with multi-agent workflow inside a SINGLE chat keeps the conversation mode=='single'
    multi_wf = 'wf-multi-agent'
    assert client.post('/api/workflows', json={
        'id': multi_wf,
        'name': 'Multi Agent Flow',
        'nodes': [
            node('s', 'start'),
            node('a1', 'agent', agentId='ag_frontend', allowTools=False),
            node('a2', 'agent', agentId='ag_reviewer', allowTools=False),
            node('o', 'output', outputType='message'),
        ],
        'edges': [edge('s', 'a1'), edge('a1', 'a2'), edge('a2', 'o')],
    }).status_code == 201

    single_conv = client.post('/api/conversations', json={
        'mode': 'single',
        'agentIds': ['ag_frontend'],
        'title': 'Private single chat',
    }).json()['conversation']
    res = client.post(f"/api/conversations/{single_conv['id']}/messages",
                      json={'content': '/workflow "Multi Agent Flow" check'})
    assert res.status_code == 202
    wf_run_id = res.json()['workflow']['runId']
    wait_for_run(client, multi_wf, wf_run_id, 'completed')
    refreshed = next(c for c in client.get('/api/conversations').json()['conversations'] if c['id'] == single_conv['id'])
    assert refreshed['mode'] == 'single'
    assert refreshed['agentIds'] == ['ag_frontend']
