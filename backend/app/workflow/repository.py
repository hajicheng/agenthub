import json
import secrets
import sqlite3
from contextlib import nullcontext
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from app.db.client import db_read, db_tx, parse_json, row_to_conversation
from app.runner.run_queue import now_ms
from app.services.settings_service import SINGLETON_ID
from app.workflow.graph_validator import Edge, Graph, Node, Plan, validate_canvas


class Conflict(ValueError):
    pass


class Definition(Graph):
    id: str = Field(min_length=1, max_length=128, pattern=r'^[\w-]+$')
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default='', max_length=4000)


class CanvasOp(BaseModel):
    kind: Literal['node.upsert', 'node.delete', 'edge.upsert', 'edge.delete']
    id: str
    node: Node | None = None
    edge: Edge | None = None


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


WORKFLOW_SELECT = """SELECT w.*, EXISTS(
    SELECT 1 FROM app_settings s WHERE s.id=? AND s.default_workflow_id=w.id
) AS is_default FROM workflows w"""


def _workflow(row) -> dict:
    if row is None:
        raise LookupError('Workflow not found')
    keys = row.keys()
    return {'id': row['id'], 'name': row['name'], 'description': row['description'], 'revision': row['revision'],
            'version': row['version'], 'isDefault': bool(row['is_default']), 'updatedAt': row['updated_at'], 'createdAt': row['created_at'],
            'webhookToken': row['webhook_token'] if 'webhook_token' in keys else None,
            'lastScheduledAt': row['last_scheduled_at'] if 'last_scheduled_at' in keys else None,
            'nodes': parse_json(row['nodes_json'], []), 'edges': parse_json(row['edges_json'], [])}


def list_workflows() -> list[dict]:
    with db_read() as db:
        return [_workflow(row) for row in db.execute(
            WORKFLOW_SELECT + ' ORDER BY w.updated_at DESC, w.id', (SINGLETON_ID,),
        )]


def get_workflow(workflow_id: str, *, transaction: sqlite3.Connection | None = None) -> dict:
    with (db_read() if transaction is None else nullcontext(transaction)) as db:
        return _workflow(db.execute(WORKFLOW_SELECT + ' WHERE w.id=?', (SINGLETON_ID, workflow_id)).fetchone())


def save_new(definition: Definition) -> dict:
    validate_canvas(definition)
    with db_tx() as db:
        now = now_ms()
        data = definition.model_dump(mode='json', exclude_none=True)
        db.execute('''INSERT INTO workflows(id,name,description,nodes_json,edges_json,created_at,updated_at)
          VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING''',
                   (definition.id, definition.name, definition.description, _json(data['nodes']), _json(data['edges']), now, now))
        return get_workflow(definition.id, transaction=db)


def duplicate_workflow(workflow_id: str, name: str | None, conversation_id: str | None) -> dict:
    with db_tx() as db:
        db.execute('BEGIN IMMEDIATE')
        source = db.execute('SELECT * FROM workflows WHERE id=?', (workflow_id,)).fetchone()
        if source is None:
            raise LookupError('Workflow not found')
        new_id = f'wf_{uuid4().hex}'
        now = now_ms()
        db.execute("""INSERT INTO workflows(id,name,description,nodes_json,edges_json,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?)""",
                   (new_id, name if name is not None else f"{source['name'][:193]} (copy)",
                    source['description'], source['nodes_json'], source['edges_json'], now, now))
        if conversation_id is not None:
            _bind_workflow(db, conversation_id, new_id)
        return get_workflow(new_id, transaction=db)


def publish_bot_workflow(db: sqlite3.Connection, source: dict, revision: int, title: str) -> dict:
    """Copy the entire graph inside the conversation transaction without duplicating schedules."""
    if source['revision'] != revision:
        raise Conflict('编排已更新，请重新打开发布窗口确认最新版本')

    def load(key: str) -> dict:
        return get_workflow(key, transaction=db)

    agents = {row[0] for row in db.execute('SELECT id FROM agents')}
    Plan(Graph.model_validate(source), agents, workflow_id=source['id'], workflow_loader=load)
    copies: dict[str, str] = {}
    now = now_ms()

    def copy_graph(graph: dict) -> str:
        new_id = f'wf_{uuid4().hex}'
        copies[graph['id']] = new_id
        for node in graph['nodes']:
            data = node['data']
            if data['kind'] == 'start':
                data['triggerType'] = 'manual'
                data.pop('cronExpression', None)
            elif data['kind'] == 'sub_workflow':
                child = data['subWorkflowId'].strip()
                data['subWorkflowId'] = copies.get(child) or copy_graph(load(child))
        name = f'Bot · {title}'
        if graph['id'] != source['id']:
            name += f" · {graph['name']}"
        db.execute("""INSERT INTO workflows(id,name,description,nodes_json,edges_json,created_at,updated_at)
                      VALUES(?,?,?,?,?,?,?)""",
                   (new_id, name[:200], graph['description'], _json(graph['nodes']), _json(graph['edges']), now, now))
        return new_id

    return load(copy_graph(source))


def delete_workflow(workflow_id: str) -> None:
    with db_tx() as db:
        if db.execute('''SELECT 1 FROM workflow_runs WHERE workflow_id=? AND status IN
                      ('queued','running','paused','waiting_approval')''', (workflow_id,)).fetchone():
            raise Conflict('Stop active runs before deleting this workflow')
        db.execute(
            "DELETE FROM bot_memory_grants WHERE scope_kind = 'workflow_node' AND scope_id = ?",
            (workflow_id,),
        )
        if not db.execute('DELETE FROM workflows WHERE id=?', (workflow_id,)).rowcount:
            raise LookupError('Workflow not found')


def bind_workflow(conversation_id: str, workflow_id: str | None) -> dict:
    with db_tx() as db:
        if workflow_id is not None:
            get_workflow(workflow_id, transaction=db)
        _bind_workflow(db, conversation_id, workflow_id)
        row = db.execute('''SELECT c.*, w.mode AS workspace_mode, w.bound_path AS workspace_bound_path
            FROM conversations c JOIN workspaces w ON w.conversation_id=c.id WHERE c.id=?''', (conversation_id,)).fetchone()
        return row_to_conversation(row, row['workspace_mode'], row['workspace_bound_path'])


def _bind_workflow(db, conversation_id: str, workflow_id: str | None) -> None:
    if not db.execute('UPDATE conversations SET workflow_id=? WHERE id=?', (workflow_id, conversation_id)).rowcount:
        raise LookupError('Conversation not found')


def collect_agents(
    workflow: dict, node_id: str | None = None, seen: set[str] | None = None,
    *, transaction: sqlite3.Connection | None = None,
) -> list[str]:
    seen = set() if seen is None else seen
    seen.add(workflow['id'])
    found: list[str] = []
    for node in workflow['nodes']:
        if node_id is not None and node['id'] != node_id:
            continue
        data = node['data']
        if data['kind'] == 'agent':
            found.extend(data[key] for key in ('agentId', 'fallbackAgentId') if data.get(key))
        if data['kind'] == 'sub_workflow':
            sub_id = (data.get('subWorkflowId') or '').strip()
            if sub_id and sub_id not in seen:
                child = get_workflow(sub_id, transaction=transaction)
                found.extend(collect_agents(child, seen=seen, transaction=transaction))
    return list(dict.fromkeys(found))


def update_canvas(workflow_id: str, revision: int, ops: list[CanvasOp]) -> dict:
    with db_tx() as db:
        workflow = get_workflow(workflow_id, transaction=db)
        if workflow['revision'] != revision:
            raise Conflict('Workflow revision changed')
        nodes = {node['id']: node for node in workflow['nodes']}
        edges = {edge['id']: edge for edge in workflow['edges']}
        for op in ops:
            if op.kind == 'node.upsert' and op.node and op.node.id == op.id:
                prev = nodes.get(op.id)
                nxt = op.node.model_dump(mode='json', exclude_none=True)
                if prev:
                    prev_data = prev.get('data') or {}
                    nxt_data = nxt.get('data') or {}
                    if prev_data.get('kind') == 'bot' and (
                        nxt_data.get('kind') != 'bot' or prev_data.get('botId') != nxt_data.get('botId')
                    ):
                        from app.services.bot_service import revoke_workflow_node_grants
                        revoke_workflow_node_grants(db, workflow_id, op.id)
                nodes[op.id] = nxt
            elif op.kind == 'node.delete':
                if (nodes.get(op.id) or {}).get('data', {}).get('kind') == 'bot':
                    from app.services.bot_service import revoke_workflow_node_grants
                    revoke_workflow_node_grants(db, workflow_id, op.id)
                nodes.pop(op.id, None)
                edges = {key: edge for key, edge in edges.items() if op.id not in (edge['source'], edge['target'])}
            elif op.kind == 'edge.upsert' and op.edge and op.edge.id == op.id:
                edges[op.id] = op.edge.model_dump(mode='json', exclude_none=True)
            elif op.kind == 'edge.delete':
                edges.pop(op.id, None)
            else:
                raise ValueError(f'Invalid canvas operation for {op.id}')
        graph = Graph(nodes=list(nodes.values()), edges=list(edges.values()))
        validate_canvas(graph)
        data = graph.model_dump(mode='json', exclude_none=True)
        db.execute('UPDATE workflows SET nodes_json=?,edges_json=?,revision=revision+1,updated_at=? WHERE id=?',
                   (_json(data['nodes']), _json(data['edges']), now_ms(), workflow_id))
        return get_workflow(workflow_id, transaction=db)


def update_meta(workflow_id: str, values: dict) -> dict:
    with db_tx() as db:
        workflow = get_workflow(workflow_id, transaction=db)
        definition = Definition.model_validate({**workflow, **values})
        db.execute('UPDATE workflows SET name=?,description=?,revision=revision+1,updated_at=? WHERE id=?',
                   (definition.name, definition.description, now_ms(), workflow_id))
        return get_workflow(workflow_id, transaction=db)


def read_run(run_id: str) -> dict:
    with db_read() as db:
        row = db.execute('SELECT * FROM workflow_runs WHERE id=?', (run_id,)).fetchone()
        if row is None:
            raise LookupError('Workflow run not found')
        return dict(row)


def latest_nodes(run_id: str) -> dict[str, dict]:
    with db_read() as db:
        rows = db.execute('SELECT * FROM workflow_node_runs WHERE workflow_run_id=? ORDER BY rowid', (run_id,))
        latest = {}
        for row in rows:
            key = row['node_id']
            latest.pop(key, None)
            latest[key] = dict(row)
        return latest


def create_run(db, workflow: dict, conversation_id: str, path: str, mode: str, data: dict, request_id: str,
               selected_node: str | None, *, trigger_type: str | None = None,
               parent_run_id: str | None = None) -> str:
    run_id = 'wr_' + uuid4().hex
    now = now_ms()
    effective_trigger = 'single_node' if selected_node else (trigger_type or 'manual')
    db.execute('''INSERT INTO workflow_runs(id,workflow_id,conversation_id,idempotency_key,trigger_type,status,
            workspace_path,workspace_mode,graph_snapshot_json,input_json,parent_workflow_run_id,created_at,updated_at)
            VALUES(?,?,?,?,?,'queued',?,?,?,?,?,?,?)''',
                   (run_id, workflow['id'], conversation_id, request_id, effective_trigger,
                    path, mode, _json(workflow), _json(data), parent_run_id, now, now))
    for node in workflow['nodes']:
        if not selected_node or selected_node == node['id']:
            add_attempt(db, run_id, node['id'], node['data']['kind'], node['data'].get('agentId'),
                        request_id if selected_node else None)
    return run_id


def add_attempt(db, run_id: str, node_id: str, kind: str, agent_id: str | None, request_id: str | None = None) -> str:
    node_run_id = 'wn_' + uuid4().hex
    db.execute('''INSERT INTO workflow_node_runs(id,workflow_run_id,node_id,node_kind,agent_id,attempt,status,idempotency_key)
        SELECT ?,?,?,?,?,COALESCE(MAX(attempt),0)+1,'pending',? FROM workflow_node_runs
        WHERE workflow_run_id=? AND node_id=?''', (node_run_id, run_id, node_id, kind, agent_id, request_id, run_id, node_id))
    return node_run_id


def claim(node_run_id: str, snapshot: dict, input_hash: str) -> bool:
    with db_tx() as db:
        return bool(db.execute('''UPDATE workflow_node_runs SET status='running',started_at=?,
            input_snapshot_json=?,input_hash=? WHERE id=? AND status IN ('pending','queued')''',
                               (now_ms(), _json(snapshot), input_hash, node_run_id)).rowcount)


def finish(run_id: str, node_run_id: str, status: str, *, output: dict | None = None, error: str | None = None) -> None:
    with db_tx() as db:
        node = db.execute('SELECT node_id FROM workflow_node_runs WHERE id=?', (node_run_id,)).fetchone()
        db.execute('UPDATE workflow_node_runs SET status=?,output_json=?,error=?,ended_at=? WHERE id=?',
                   (status, _json(output) if output is not None else None, error, now_ms(), node_run_id))
        context = parse_json(db.execute('SELECT context_json FROM workflow_runs WHERE id=?', (run_id,)).fetchone()[0], {})
        if output is None or status != 'completed':
            context.pop(node['node_id'], None)
        else:
            context[node['node_id']] = output
        db.execute('UPDATE workflow_runs SET context_json=?,updated_at=? WHERE id=?', (_json(context), now_ms(), run_id))


def set_status(run_id: str, status: str, error: str | None = None) -> None:
    now = now_ms()
    ended = now if status in ('completed', 'failed', 'cancelled', 'interrupted') else None
    with db_tx() as db:
        db.execute('UPDATE workflow_runs SET status=?,error=?,updated_at=?,ended_at=? WHERE id=?', (status, error, now, ended, run_id))


def set_worktree(node_run_id: str, path: str | None) -> None:
    with db_tx() as db:
        db.execute('UPDATE workflow_node_runs SET worktree_path=? WHERE id=?', (path, node_run_id))


def switch_agent(node_run_id: str, agent_id: str, snapshot_fields: dict) -> None:
    """Re-point a node attempt at a fallback Agent (and its isolated thread scope) in one transaction."""
    with db_tx() as db:
        row = db.execute('SELECT input_snapshot_json FROM workflow_node_runs WHERE id=?', (node_run_id,)).fetchone()
        snapshot = {**parse_json(row[0], {}), **snapshot_fields}
        for key in ('modelId', 'providerOptions', 'approvalMode'):
            snapshot.pop(key, None)
        db.execute('UPDATE workflow_node_runs SET agent_id=?,input_snapshot_json=? WHERE id=?',
                   (agent_id, _json(snapshot), node_run_id))


def run_stats(run_id: str) -> dict:
    """Aggregate wall-clock time and token usage over the latest attempt of every node."""
    totals: dict[str, float] = {}
    duration = 0
    nodes = {}
    for key, attempt in latest_nodes(run_id).items():
        output = parse_json(attempt['output_json'], None) or {}
        ms = output.get('durationMs') or 0
        usage = output.get('usage') or {}
        duration += ms
        for name, value in usage.items():
            totals[name] = totals.get(name, 0) + value
        if ms or usage:
            nodes[key] = {'durationMs': ms, 'usage': usage}
    return {'durationMs': duration, 'usage': totals, 'nodes': nodes}


def ensure_webhook_token(workflow_id: str, *, rotate: bool = False) -> str:
    with db_tx() as db:
        row = db.execute('SELECT webhook_token FROM workflows WHERE id=?', (workflow_id,)).fetchone()
        if row is None:
            raise LookupError('Workflow not found')
        if row['webhook_token'] and not rotate:
            return row['webhook_token']
        token = 'whk_' + secrets.token_urlsafe(24)
        db.execute('UPDATE workflows SET webhook_token=?,updated_at=? WHERE id=?', (token, now_ms(), workflow_id))
        return token


def revoke_webhook_token(workflow_id: str) -> None:
    with db_tx() as db:
        if not db.execute('UPDATE workflows SET webhook_token=NULL,updated_at=? WHERE id=?',
                          (now_ms(), workflow_id)).rowcount:
            raise LookupError('Workflow not found')


def open_gate(node_run_id: str, payload: dict) -> None:
    with db_tx() as db:
        db.execute("UPDATE workflow_node_runs SET status='waiting_approval',gate_json=? WHERE id=? AND status='running'",
                   (_json(payload), node_run_id))


def active_run_tree(run_id: str) -> list[str]:
    """Return [run_id, *descendant_sub_workflow_run_ids] via recursive CTE."""
    with db_read() as db:
        rows = db.execute('''WITH RECURSIVE tree(id) AS (
                SELECT ?
                UNION ALL
                SELECT r.id FROM workflow_runs r JOIN tree t ON r.parent_workflow_run_id = t.id
            )
            SELECT id FROM tree''', (run_id,)).fetchall()
        return [row[0] for row in rows]


def run_belongs_to_workflow(run_id: str, workflow_id: str) -> bool:
    """True when `run_id` itself or one of its ancestor runs belongs to `workflow_id`."""
    with db_read() as db:
        row = db.execute('''WITH RECURSIVE ancestors(id, workflow_id, parent_id) AS (
                SELECT id, workflow_id, parent_workflow_run_id FROM workflow_runs WHERE id=?
                UNION ALL
                SELECT r.id, r.workflow_id, r.parent_workflow_run_id
                FROM workflow_runs r JOIN ancestors a ON r.id = a.parent_id
            )
            SELECT 1 FROM ancestors WHERE workflow_id=? LIMIT 1''', (run_id, workflow_id)).fetchone()
        return row is not None


def pending_gates(run_id: str) -> list[dict]:
    run_ids = active_run_tree(run_id)
    if not run_ids:
        return []
    placeholders = ','.join('?' for _ in run_ids)
    with db_read() as db:
        rows = db.execute(f'''SELECT gate_json FROM workflow_node_runs WHERE workflow_run_id IN ({placeholders})
            AND status='waiting_approval' AND gate_json IS NOT NULL ORDER BY started_at, rowid''', run_ids)
        return [gate for row in rows if (gate := parse_json(row[0], None)) and gate.get('status') == 'pending']


def get_gate_for_workflow(workflow_id: str, gate_id: str) -> dict | None:
    if not gate_id.startswith('gate_'):
        return None
    node_run_id = gate_id.removeprefix('gate_')
    with db_read() as db:
        row = db.execute('SELECT workflow_run_id, gate_json FROM workflow_node_runs WHERE id=?',
                         (node_run_id,)).fetchone()
    if not row or not row['gate_json']:
        return None
    if not run_belongs_to_workflow(row['workflow_run_id'], workflow_id):
        return None
    gate = parse_json(row['gate_json'], None)
    return gate if isinstance(gate, dict) and gate.get('id') == gate_id else None


def resolve_gate(workflow_id: str, gate_id: str, request_id: str, decision: dict) -> tuple[str, str] | None:
    """Atomically resolve a human_gate approval by primary key with status='waiting_approval' CAS."""
    if not gate_id.startswith('gate_'):
        return None
    node_run_id = gate_id.removeprefix('gate_')
    with db_tx() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT id, workflow_run_id, status, gate_json FROM workflow_node_runs WHERE id=?',
                         (node_run_id,)).fetchone()
        if not row or not row['gate_json']:
            return None
        # Check lineage inside the same connection
        belongs = db.execute('''WITH RECURSIVE ancestors(id, workflow_id, parent_id) AS (
                SELECT id, workflow_id, parent_workflow_run_id FROM workflow_runs WHERE id=?
                UNION ALL
                SELECT r.id, r.workflow_id, r.parent_workflow_run_id
                FROM workflow_runs r JOIN ancestors a ON r.id = a.parent_id
            )
            SELECT 1 FROM ancestors WHERE workflow_id=? LIMIT 1''', (row['workflow_run_id'], workflow_id)).fetchone()
        if not belongs:
            return None
        dup = db.execute('''SELECT id FROM workflow_node_runs
            WHERE id != ? AND gate_json IS NOT NULL AND json_extract(gate_json, '$.resolvedRequestId') = ?
            LIMIT 1''', (node_run_id, request_id)).fetchone()
        if dup:
            raise Conflict('Workflow approval request ID is already in use')
        gate = parse_json(row['gate_json'], None) or {}
        if gate.get('id') != gate_id:
            return None
        if gate.get('status') != 'pending':
            if gate.get('resolvedRequestId') == request_id:
                return row['workflow_run_id'], node_run_id
            raise Conflict('Human gate has already been resolved')
        if row['status'] != 'waiting_approval':
            raise Conflict(f"Cannot resolve human gate in node state {row['status']}")
        updated = {**gate, 'status': 'resolved', 'resolvedRequestId': request_id,
                   'resolvedAt': now_ms(), 'resolution': decision}
        changed = db.execute(
            "UPDATE workflow_node_runs SET gate_json=?,status='running' WHERE id=? AND status='waiting_approval'",
            (_json(updated), node_run_id),
        ).rowcount
        if not changed:
            raise Conflict('Human gate is no longer awaiting approval')
        return row['workflow_run_id'], node_run_id
