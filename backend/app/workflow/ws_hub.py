import asyncio
import json
from collections import OrderedDict
from contextlib import suppress
from typing import Literal
from uuid import uuid4

from fastapi import WebSocket
from pydantic import BaseModel, Field

from app.db.client import db_read, row_to_message
from app.routers.ws import RequestFrame, _cancel_tasks, _respond, track_connection
from app.runner.agent_runner import agent_runner
from app.runner.run_queue import now_ms
from app.services.agent_service import list_agents_ordered
from app.services.event_bus import event_bus
from app.services.hitl_approval import DecisionRequest, answer_question, pending_approvals, pending_signals, resolve_approval
from app.services.provider_instances import external_catalog, provider_instances
from app.services.settings_service import get_app_settings
from app.tools.command_scope import command_scopes, read_log
from app.workflow import repository as repo
from app.workflow.workflow_engine import workflow_engine

_batches: OrderedDict[tuple[str, str, str], int] = OrderedDict()


class Batch(BaseModel):
    clientOpId: str = Field(min_length=1, max_length=128)
    baseRevision: int = Field(ge=0)
    ops: list[repo.CanvasOp] = Field(min_length=1, max_length=2500)


class Launch(BaseModel):
    idempotencyKey: str = Field(min_length=1, max_length=128)
    conversationId: str | None = None
    workspacePath: str | None = None
    input: dict = Field(default_factory=dict)


class Debug(Launch):
    runId: str | None = None
    nodeId: str
    inputOverride: dict | None = None


class Control(BaseModel):
    runId: str
    action: Literal['pause', 'resume', 'cancel', 'steer']
    nodeId: str | None = None
    text: str | None = Field(default=None, max_length=100_000)


class Approval(BaseModel):
    idempotencyKey: str = Field(min_length=1, max_length=128)
    approvalId: str
    decision: Literal['approve', 'reject', 'answer']
    editedArgs: dict | None = None
    answers: dict | None = None
    note: str | None = Field(default=None, max_length=4000)


def _resolve_human_gate(workflow_id: str, data: Approval) -> bool:
    if not data.approvalId.startswith('gate_'):
        return False
    gate = repo.get_gate_for_workflow(workflow_id, data.approvalId)
    if gate is None:
        raise LookupError('Workflow human gate not found')
    mode = gate.get('gateMode', 'approve')
    note = (data.note or '').strip()
    if mode == 'approve':
        if data.decision not in ('approve', 'reject'):
            raise ValueError('Approve gate requires approve or reject decision')
        decision_payload = {'decision': data.decision, 'note': note or None}
    else:
        if data.decision != 'answer' or not isinstance(data.answers, dict) or not data.answers:
            raise ValueError('Choice gate requires an answer selection')
        questions = gate.get('questions') or []
        q_text = questions[0]['question'] if questions else gate.get('prompt', '')
        entry = data.answers.get(q_text) or next(iter(data.answers.values()))
        if not isinstance(entry, dict):
            raise ValueError('Invalid choice gate answer format')
        labels = [str(x).strip() for x in (entry.get('selectedLabels') or ()) if str(x).strip()]
        allowed = {opt['label'] for q in questions for opt in q.get('options', ())}
        if not labels or (allowed and not set(labels) <= allowed):
            raise ValueError('Select at least one valid option')
        if not gate.get('multiSelect') and len(labels) > 1:
            labels = labels[:1]
        freeform = (entry.get('freeformNote') or note or '').strip()
        decision_payload = {'decision': 'answer', 'selectedLabels': labels, 'note': freeform or None}
    resolved = repo.resolve_gate(workflow_id, data.approvalId, data.idempotencyKey, decision_payload)
    if resolved is None:
        raise LookupError('Workflow human gate not found')
    workflow_engine.notify_gate(resolved[1])
    return True


def _respond_to_approval(workflow_id: str, data: Approval) -> None:
    if _resolve_human_gate(workflow_id, data):
        return
    with db_read() as db:
        owner = db.execute('''SELECT r.id AS workflow_run_id, r.conversation_id, s.kind
            FROM run_signals s JOIN workflow_node_runs n ON n.agent_run_id=s.run_id
            JOIN workflow_runs r ON r.id=n.workflow_run_id WHERE s.id=?''',
                           (data.approvalId,)).fetchone()
    if owner is None or not repo.run_belongs_to_workflow(owner['workflow_run_id'], workflow_id):
        raise LookupError('Workflow approval not found')
    conversation = owner['conversation_id']
    if owner['kind'] == 'ask_user' and data.decision == 'answer' and data.answers is not None:
        agent_run_id = answer_question(conversation, data.approvalId, data.answers, workflow_request_id=data.idempotencyKey)
    else:
        decision = DecisionRequest(action=data.decision, editedArgs=data.editedArgs)
        agent_run_id = resolve_approval(conversation, data.approvalId, decision, workflow_request_id=data.idempotencyKey)
    agent_runner.resume_signal(agent_run_id)


def _patch(workflow_id: str, request_id: str, workflow: dict, ops: list) -> None:
    event_bus.publish({'type': 'workflow.canvas.patch', 'workflowId': workflow_id, 'revision': workflow['revision'],
                       'ops': ops, 'workflow': workflow, 'sourceClientId': request_id, 'timestamp': now_ms()})


def _record_revision(key: tuple[str, str, str], revision: int) -> None:
    _batches[key] = revision
    if len(_batches) > 500:
        _batches.popitem(last=False)


def _handle(workflow_id: str, client_id: str, request: RequestFrame) -> dict:
    if request.method == 'ping':
        return {}
    if request.method == 'element.batch':
        batch = Batch.model_validate(request.data)
        key = (workflow_id, request.method, batch.clientOpId)
        if key in _batches:
            _batches.move_to_end(key)
            return {'revision': _batches[key]}
        workflow = repo.update_canvas(workflow_id, batch.baseRevision, batch.ops)
        _record_revision(key, workflow['revision'])
        _patch(workflow_id, client_id, workflow, [op.model_dump(mode='json') for op in batch.ops])
        return {'revision': workflow['revision']}
    if request.method == 'workflow.meta.update':
        token = request.data.get('clientOpId')
        if token is not None and (not isinstance(token, str) or not 1 <= len(token) <= 128):
            raise ValueError('Invalid metadata operation ID')
        key = (workflow_id, request.method, token) if token else None
        if key and key in _batches:
            _batches.move_to_end(key)
            return {'revision': _batches[key]}
        values = {key: value for key, value in request.data.items() if key in ('name', 'description')}
        if not values:
            raise ValueError('Provide workflow name or description')
        if 'baseRevision' in request.data and request.data['baseRevision'] != repo.get_workflow(workflow_id)['revision']:
            raise repo.Conflict('Workflow revision changed')
        workflow = repo.update_meta(workflow_id, values)
        if key:
            _record_revision(key, workflow['revision'])
        _patch(workflow_id, client_id, workflow, [])
        return {'revision': workflow['revision']}
    if request.method in ('workflow.run', 'node.run'):
        if request.method == 'node.run':
            data = Debug.model_validate(request.data)
            if data.runId:
                return {'runId': workflow_engine.rerun(workflow_id, data.runId, data.nodeId, data.idempotencyKey, data.inputOverride)}
            node_id = data.nodeId
            payload = data.inputOverride if data.inputOverride is not None else data.input
        else:
            data = Launch.model_validate(request.data)
            node_id = None
            payload = data.input
        run_id = workflow_engine.start(workflow_id, data.idempotencyKey, payload, conversation_id=data.conversationId,
                                       workspace_path=data.workspacePath, node_id=node_id)
        return {'runId': run_id}
    if request.method == 'run.control':
        data = Control.model_validate(request.data)
        workflow_engine.control(workflow_id, data.runId, data.action, data.nodeId, data.text)
        return {}
    if request.method == 'approval.respond':
        _respond_to_approval(workflow_id, Approval.model_validate(request.data))
        return {}
    raise LookupError('Unknown workflow method')


def snapshot(workflow_id: str, selected_run: str | None = None) -> dict:
    with db_read() as db:
        workflow = repo.get_workflow(workflow_id, transaction=db)
        default_workflow_id = get_app_settings()["defaultWorkflowId"]
        rows = db.execute('SELECT * FROM workflow_runs WHERE workflow_id=? ORDER BY created_at DESC, rowid DESC',
                          (workflow_id,)).fetchall()
        active = next((row for row in rows if row['status'] in ('queued', 'running', 'waiting_approval', 'paused')), None)
        run = next((row for row in rows if row['id'] == selected_run), None) if selected_run else active or (rows[0] if rows else None)
        if selected_run and run is None:
            raise LookupError('Workflow run not found')
        attempts = list(repo.latest_nodes(run['id']).values()) if run else []
        logs = {}
        for attempt in attempts:
            if attempt['agent_run_id']:
                logs[attempt['node_id']] = [row_to_message(row) for row in db.execute(
                    "SELECT * FROM messages WHERE run_id=? AND role='agent' ORDER BY created_at, rowid", (attempt['agent_run_id'],))]
                for message in logs[attempt['node_id']]:
                    message['parts'] = agent_runner.snapshot_parts(attempt['agent_run_id'], message)
    approvals = repo.pending_gates(run['id']) if run else []
    if run and run['conversation_id']:
        tree_run_ids = repo.active_run_tree(run['id'])
        placeholders = ','.join('?' for _ in tree_run_ids)
        with db_read() as db:
            agent_run_rows = db.execute(
                f'SELECT agent_run_id FROM workflow_node_runs WHERE workflow_run_id IN ({placeholders}) AND agent_run_id IS NOT NULL',
                tree_run_ids,
            ).fetchall()
        node_ids = {row[0] for row in agent_run_rows}
        approvals.extend(approval for approval in pending_approvals(run['conversation_id'])
                         + pending_signals(run['conversation_id'], 'ask_user') if approval.get('runId') in node_ids)
    for attempt in attempts:
        node_logs = logs.get(attempt['node_id'], [])
        scope = command_scopes.scopes.get(attempt['agent_run_id']) or command_scopes.scopes.get(attempt['id'])
        running_logs = set(scope.processes) if scope else set()
        finished = [part['callId'] for message in node_logs for part in message['parts']
                    if part.get('type') == 'tool_result' and isinstance(part.get('result'), dict)
                    and isinstance(part.get('callId'), str)
                    and part['result'].get('logId') == part.get('callId') and part.get('callId') not in running_logs]
        if attempt['node_kind'] == 'script' and attempt['id'] not in running_logs:
            finished.append(attempt['id'])
        tails = []
        for log_id in finished[-3:]:
            with suppress(LookupError, OSError, ValueError):
                tails.append(read_log(log_id)['content'][-8000:])
        if scope:
            tails.extend(tail for command in scope.processes.values() for tail in command.tails.values() if tail)
        if tails:
            logs.setdefault(attempt['node_id'], []).append({'parts': [{'type': 'text', 'content': '\n'.join(tails)}]})
    agents = list_agents_ordered()
    providers = provider_instances.list()
    return {'workflow': workflow, 'revision': workflow['revision'], 'eventId': event_bus.last_event_id(),
            'activeRun': run_view(run, with_stats=True) if run else None,
            'runs': [run_view(row) for row in rows], 'nodeRuns': [node_run_view(row) for row in attempts], 'logs': logs, 'approvals': approvals,
            'availableAgents': [{key: agent[key] for key in (
                'id', 'name', 'adapterName', 'providerInstanceId', 'avatar', 'modelId', 'providerOptions', 'isBuiltin',
            )} for agent in agents],
            'providerSnapshots': [{**{key: provider[key] for key in ('id', 'driverKind', 'displayName', 'accentColor', 'enabled')},
                                   'snapshot': provider['lastSnapshot']} for provider in providers],
            'defaultWorkflowId': default_workflow_id,
            'externalCatalog': external_catalog(providers, agents)}


_SAFE_NODE_RUN_KEYS = (
    'id', 'workflow_run_id', 'node_id', 'node_kind', 'attempt', 'status',
    'agent_id', 'agent_run_id', 'provider_session_id', 'worktree_path',
    'input_hash', 'output_json', 'error', 'started_at', 'ended_at',
)
_SAFE_INPUT_SNAPSHOT_KEYS = (
    'input', 'allowTools', 'sessionScopeKey', 'prompt', 'botId', 'targetKind',
    'modelId', 'providerOptions', 'approvalMode', 'workspacePath', 'worktreeBranch',
)


def _sanitize_input_snapshot_json(raw: object) -> str:
    if not isinstance(raw, str) or not raw:
        return '{}'
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return '{}'
    if not isinstance(parsed, dict):
        return '{}'
    safe = {k: parsed[k] for k in _SAFE_INPUT_SNAPSHOT_KEYS if k in parsed}
    return json.dumps(safe, ensure_ascii=False)


def node_run_view(row: dict) -> dict:
    view = {k: row[k] for k in _SAFE_NODE_RUN_KEYS if k in row}
    if 'input_snapshot_json' in row:
        view['input_snapshot_json'] = _sanitize_input_snapshot_json(row['input_snapshot_json'])
    return view


def run_view(row, *, with_stats: bool = False) -> dict:
    view = {'runId': row['id'], 'workflowId': row['workflow_id'], 'conversationId': row['conversation_id'],
            'status': row['status'], 'updatedAt': row['updated_at'], 'error': row['error']}
    if with_stats:
        view['stats'] = repo.run_stats(row['id'])
    return view


async def _notification(socket: WebSocket, lock: asyncio.Lock, method: str, data: dict) -> None:
    async with lock:
        await socket.send_json({'type': 'notification', 'method': method, 'data': data, 'timestamp': now_ms()})


def _active_routes(workflow_id: str) -> dict[str, tuple[str, str, int]]:
    with db_read() as db:
        rows = db.execute('''SELECT COALESCE(n.agent_run_id, n.id),n.workflow_run_id,n.node_id,n.attempt
            FROM workflow_runs r JOIN workflow_node_runs n ON n.workflow_run_id=r.id
            WHERE r.workflow_id=? AND (n.agent_run_id IS NOT NULL OR n.node_kind='script')
            AND n.status IN ('running','waiting_approval')''', (workflow_id,))
        return {row[0]: (row[1], row[2], row[3]) for row in rows}


def _route(workflow_id: str, event: dict, routes: dict[str, tuple[str, str, int]]) -> tuple[str, dict] | None:
    if event.get('workflowId') == workflow_id:
        match event['type']:
            case 'workflow.canvas.patch':
                return 'canvas.patch', event
            case 'workflow.run.updated':
                return 'run.status', {**event, 'conversationId': event.get('conversationId')}
            case 'workflow.node.updated':
                node = node_run_view(event['node'])
                route_key = node.get('agent_run_id') or (node.get('id') if node.get('node_kind') == 'script' else None)
                for stale in [key for key, route in routes.items()
                              if route[:2] == (event['runId'], event['nodeId']) and key != route_key]:
                    routes.pop(stale, None)  # earlier correction/fallback rounds of this node
                if route_key:
                    if node['status'] in ('running', 'waiting_approval'):
                        routes[route_key] = (event['runId'], event['nodeId'], event['attempt'])
                    else:
                        routes.pop(route_key, None)
                return 'node.event', {**event, 'kind': 'status', 'payload': node}
            case 'workflow.gate.pending':
                return 'node.event', {'runId': event['runId'], 'nodeId': event['nodeId'], 'attempt': 1,
                                      'kind': 'gate.pending', 'payload': event['gate']}
    agent_run_id = event.get('runId')
    for field in ('approval', 'pendingQuestion', 'pendingWrite', 'pendingCommand'):
        if not agent_run_id and isinstance(event.get(field), dict):
            agent_run_id = event[field].get('runId')
    if node := routes.get(agent_run_id):
        return 'node.event', {'runId': node[0], 'nodeId': node[1], 'attempt': node[2], 'kind': event['type'], 'payload': event}
    return None


async def _send(socket: WebSocket, lock: asyncio.Lock, workflow_id: str, queue,
                routes: dict[str, tuple[str, str, int]]) -> None:
    while True:
        entry = await queue.get()
        routed = _route(workflow_id, entry.event, routes)
        if routed is None:
            continue
        method, data = routed
        if data.get('kind') in ('part.delta', 'tool.output.delta'):
            await asyncio.sleep(0.08)
            events = [{**data, 'eventId': entry.id}]
            for _ in range(min(queue.qsize(), 250)):
                queued = queue.get_nowait()
                following = _route(workflow_id, queued.event, routes)
                if following is None:
                    continue
                if following[1].get('kind') in ('part.delta', 'tool.output.delta'):
                    events.append({**following[1], 'eventId': queued.id})
                else:
                    await _notification(socket, lock, 'node.event', {'kind': 'batch', 'payload': events})
                    await _notification(socket, lock, *following)
                    break
            else:
                await _notification(socket, lock, 'node.event', {'kind': 'batch', 'payload': events})
        else:
            await _notification(socket, lock, method, data)


async def _receive(socket: WebSocket, lock: asyncio.Lock, workflow_id: str, client_id: str) -> None:
    while True:
        request = RequestFrame.model_validate_json(await socket.receive_text())
        try:
            result = _handle(workflow_id, client_id, request)
        except repo.Conflict as exc:
            await _respond(socket, lock, request, code=409, message=str(exc))
        except LookupError as exc:
            await _respond(socket, lock, request, code=404, message=str(exc))
        except (ValueError, OSError) as exc:
            await _respond(socket, lock, request, code=422, message=str(exc))
        else:
            await _respond(socket, lock, request, result)


async def connect(socket: WebSocket, workflow_id: str) -> None:
    async def serve(connection: WebSocket) -> None:
        lock = asyncio.Lock()
        request = RequestFrame.model_validate_json(await asyncio.wait_for(connection.receive_text(), 15))
        if request.method != 'init' or request.data.get('workflowId') != workflow_id:
            await _respond(connection, lock, request, code=409, message='Initialize this workflow first')
            await connection.close(code=1008)
            return
        client_id = request.data.get('clientId')
        if not isinstance(client_id, str) or not 1 <= len(client_id) <= 128:
            client_id = uuid4().hex
        queue, unsubscribe = event_bus.subscribe()
        tasks = []
        try:
            try:
                data = snapshot(workflow_id)
                routes = _active_routes(workflow_id)
            except LookupError:
                await _respond(connection, lock, request, code=404, message='Workflow not found')
                await connection.close(code=4004)
                return
            await _respond(connection, lock, request, data)
            tasks = [asyncio.create_task(_receive(connection, lock, workflow_id, client_id)),
                     asyncio.create_task(_send(connection, lock, workflow_id, queue, routes))]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if not task.cancelled():
                    task.result()
        finally:
            unsubscribe()
            await _cancel_tasks(*tasks)

    await track_connection(socket, serve)
