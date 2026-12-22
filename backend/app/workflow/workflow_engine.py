import asyncio
import hashlib
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from weakref import WeakValueDictionary

from app.config import get_workspaces_root
from app.db.client import db_read, db_tx, parse_json
from app.runner.agent_runner import agent_runner
from app.runner.run_queue import now_ms, publish
from app.services.conversation_service import (
    create_conversation, insert_user_message, publish_user_message, workflow_conversation_roster,
)
from app.services.event_bus import event_bus
from app.services.fs_service import get_workspace_for_conversation
from app.services.settings_service import get_app_settings
from app.services.workspace_utils import get_effective_cwd
from app.workflow import repository as repo
from app.workflow.graph_validator import Graph, Plan
from app.workflow.node_executors import AgentAborted, execute_agent, execute_human_gate, execute_script, execute_value
from app.workflow.template_eval import render, render_prompt
from app.workflow.worktree import worktrees

logger = logging.getLogger(__name__)
RUNNING = {'queued', 'running', 'waiting_approval'}
SETTLED = {'completed', 'skipped'}


class WorkflowEngine:
    def __init__(self):
        self.tasks: dict[str, asyncio.Task] = {}
        self.nodes: dict[str, dict[str, asyncio.Task]] = {}
        self.workspace_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self.agent_slots = asyncio.Condition()
        self.active_agents = 0
        self.cancelling: set[str] = set()
        self.reaping: set[asyncio.Task] = set()
        self.gate_events: dict[str, asyncio.Event] = {}

    def notify_gate(self, node_run_id: str) -> None:
        if waiter := self.gate_events.get(node_run_id):
            waiter.set()

    def recover(self) -> None:
        self.agent_slots = asyncio.Condition()
        self.active_agents = 0
        self.workspace_locks.clear()
        with db_tx() as db:
            db.execute('''UPDATE workflow_runs SET status='interrupted',error='server_restarted',updated_at=?,ended_at=?
                WHERE status IN ('queued','running','waiting_approval') OR (status='paused' AND EXISTS
                    (SELECT 1 FROM workflow_node_runs n WHERE n.workflow_run_id=workflow_runs.id
                       AND n.status IN ('queued','running','waiting_approval')))''', (now_ms(), now_ms()))
            db.execute('''UPDATE workflow_node_runs SET status='interrupted',error='server_restarted',ended_at=?
                WHERE status IN ('pending','queued','running','waiting_approval') AND workflow_run_id IN
                (SELECT id FROM workflow_runs WHERE status='interrupted' AND error='server_restarted')''', (now_ms(),))

    async def shutdown(self) -> None:
        tasks = tuple(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.reaping:  # let in-flight `git worktree remove` finish so no .git lock is left behind
            await asyncio.wait(tuple(self.reaping), timeout=5)

    @asynccontextmanager
    async def _agent_slot(self):
        async with self.agent_slots:
            await self.agent_slots.wait_for(lambda: self.active_agents < get_app_settings()['workflowAgentLimit'])
            self.active_agents += 1
        try:
            yield
        finally:
            async with self.agent_slots:
                self.active_agents -= 1
                self.agent_slots.notify_all()

    def _plan(self, workflow: dict, node_id: str | None = None, *, call_stack: tuple[str, ...] = ()) -> Plan:
        with db_read() as db:
            agents = {row[0] for row in db.execute('SELECT id FROM agents')}
        return Plan(Graph.model_validate(workflow), agents, single_node=node_id,
                    workflow_id=workflow.get('id'), workflow_loader=repo.get_workflow, call_stack=call_stack)

    def start(self, workflow_id: str, token: str, data: dict, *, conversation_id: str | None = None,
              workspace_path: str | None = None, node_id: str | None = None,
              trigger_type: str | None = None, parent_run_id: str | None = None,
              call_stack: tuple[str, ...] = (), trigger_message: dict | None = None,
              bot_member: dict | None = None) -> str:
        new_workspace: Path | None = None
        try:
            with db_tx() as db:
                db.execute('BEGIN IMMEDIATE')
                prior = db.execute(
                    """SELECT r.id,r.workflow_id,r.conversation_id,n.node_id FROM workflow_runs r
                       LEFT JOIN workflow_node_runs n ON n.workflow_run_id=r.id AND n.idempotency_key=r.idempotency_key
                       WHERE r.idempotency_key=?""", (token,),
                ).fetchone()
                if prior:
                    if (prior['workflow_id'] != workflow_id or prior['node_id'] != node_id
                            or (conversation_id and prior['conversation_id'] != conversation_id)):
                        raise repo.Conflict('Run request ID is already in use')
                    return prior['id']

                if trigger_message is not None:
                    if not conversation_id or trigger_message['conversationId'] != conversation_id:
                        raise ValueError('Workflow trigger conversation mismatch')
                    if db.execute("""SELECT 1 FROM workflow_runs WHERE conversation_id=?
                                   AND status IN ('queued','running','waiting_approval') LIMIT 1""",
                                  (conversation_id,)).fetchone():
                        raise RuntimeError('当前会话已有正在运行的编排，请等待完成或先停止后再发送')
                    if db.execute("""SELECT 1 FROM agent_runs WHERE conversation_id=? AND status='running'
                                   AND parent_run_id IS NULL AND COALESCE(request_id,'') NOT LIKE 'workflow:%'
                                   LIMIT 1""", (conversation_id,)).fetchone():
                        raise RuntimeError('普通对话正在运行，请等待完成或先停止后再执行编排')
                    insert_user_message(db, trigger_message)

                json.dumps(data, allow_nan=False)
                workflow = repo.get_workflow(workflow_id, transaction=db)
                plan = self._plan(workflow, node_id, call_stack=call_stack) if call_stack else self._plan(workflow, node_id)
                if conversation_id and workspace_path:
                    raise ValueError('A conversation run inherits its workspace')
                if not conversation_id:
                    agents = repo.collect_agents(workflow, node_id, transaction=db)
                    mode, agents = workflow_conversation_roster(db, agents)
                    conversation = create_conversation(
                        mode=mode, agent_ids=agents,
                        title=workflow['name'], bound_path=workspace_path, transaction=db, workflow_id=workflow_id,
                    )
                    conversation_id = conversation['id']
                    new_workspace = get_workspaces_root(conversation['workspaceMode']) / conversation_id
                workspace = get_workspace_for_conversation(conversation_id)
                if not workspace:
                    raise LookupError('Conversation workspace not found')
                extra_run = {}
                if trigger_type is not None:
                    extra_run['trigger_type'] = trigger_type
                if parent_run_id is not None:
                    extra_run['parent_run_id'] = parent_run_id
                run_id = repo.create_run(db, workflow, conversation_id, get_effective_cwd(workspace), workspace['mode'],
                                         data, token, node_id, **extra_run)
                if bot_member:
                    db.execute('UPDATE workflow_runs SET bot_member_json=? WHERE id=?', (json.dumps(bot_member), run_id))
                elif parent_run_id:
                    db.execute('''UPDATE workflow_runs SET bot_member_json=(
                        SELECT bot_member_json FROM workflow_runs WHERE id=?) WHERE id=?''', (parent_run_id, run_id))
                if parent_run_id is None:
                    snapshots = self._freeze_workflow_bot_snapshots(
                        db, workflow, single_node=node_id, root_run_id=run_id, conversation_id=conversation_id,
                    )
                    if snapshots:
                        db.execute(
                            'UPDATE workflow_runs SET bot_snapshots_json=? WHERE id=?',
                            (json.dumps(snapshots, ensure_ascii=False), run_id),
                        )
        except Exception:
            if new_workspace is not None:
                try:
                    new_workspace.rmdir()
                except FileNotFoundError:
                    pass
                except OSError:
                    logger.warning('Unable to remove uncommitted workflow workspace for %s', conversation_id)
            raise
        if trigger_message is not None:
            publish_user_message(trigger_message)
        self._launch(run_id, plan, node_id)
        return run_id

    def rerun(self, workflow_id: str, run_id: str, node_id: str, token: str, override: dict | None) -> str:
        with db_tx() as db:
            db.execute('BEGIN IMMEDIATE')
            run = self.owned(workflow_id, run_id)
            prior = db.execute('SELECT workflow_run_id,node_id FROM workflow_node_runs WHERE idempotency_key=?',
                               (token,)).fetchone()
            if prior:
                if (prior['workflow_run_id'], prior['node_id']) != (run_id, node_id):
                    raise repo.Conflict('Node request ID is already in use')
                return run_id
            if run_id in self.tasks or run['status'] in RUNNING:
                raise repo.Conflict('Wait for active nodes to settle before rerunning a node')
            plan = self._plan(parse_json(run['graph_snapshot_json'], {}), node_id)
            data = plan.nodes[node_id].data
            repo.add_attempt(db, run_id, node_id, data.kind, data.agentId, token)
            db.execute("UPDATE workflow_runs SET status='queued',updated_at=?,ended_at=NULL WHERE id=?", (now_ms(), run_id))
        self._launch(run_id, plan, node_id, override)
        return run_id

    def owned(self, workflow_id: str, run_id: str) -> dict:
        run = repo.read_run(run_id)
        if run['workflow_id'] != workflow_id:
            raise LookupError('Workflow run not found')
        return run

    def control(self, workflow_id: str, run_id: str, action: str, node_id: str | None, text: str | None) -> None:
        run = self.owned(workflow_id, run_id)
        if action == 'cancel' and run['status'] in RUNNING | {'paused'}:
            if not node_id:
                self.cancelling.add(run_id)
            active = self.nodes.get(run_id, {})
            if node_id and node_id not in active:
                raise repo.Conflict('Node is not running')
            for key, task in active.items():
                if not node_id or key == node_id:
                    task.cancel()
            if run_id not in self.tasks:
                self.cancelling.discard(run_id)
                self._cancel_pending(run_id)
                self._status(run_id, 'cancelled')
        elif action == 'pause' and run['status'] in RUNNING:
            self._status(run_id, 'paused')
        elif action == 'resume' and run['status'] in {'paused', 'failed', 'interrupted'}:
            if run_id in self.tasks:
                self._status(run_id, 'running')
                return
            attempts = repo.latest_nodes(run_id)
            single = None
            if run['trigger_type'] == 'single_node':
                single = next((key for key in reversed(attempts) if attempts[key]['status'] not in SETTLED), None)
                if single is None:
                    raise repo.Conflict('No unfinished node to resume')
            plan = self._plan(parse_json(run['graph_snapshot_json'], {}), single)
            self._verify_resumable_bot_snapshots(run, attempts, single)
            with db_tx() as db:
                for key, node in plan.nodes.items():
                    if single and key != single:
                        continue
                    prior = attempts.get(key)
                    if not prior or prior['status'] not in SETTLED:
                        repo.add_attempt(db, run_id, key, node.data.kind, node.data.agentId)
            self._launch(run_id, plan, single)
        elif action == 'steer' and text and node_id:
            node = repo.latest_nodes(run_id).get(node_id)
            if not node or not node['agent_run_id'] or node['status'] not in ('running', 'waiting_approval'):
                raise repo.Conflict('Node has no active agent run')
            agent_runner.submit_input(run['conversation_id'], node['agent_run_id'], 'steer', text, [], None)
        else:
            raise repo.Conflict(f'Cannot {action} a workflow in state {run["status"]}')

    def _status(self, run_id: str, status: str, error: str | None = None) -> None:
        repo.set_status(run_id, status, error)
        if status in ('completed', 'cancelled'):
            self._reap(run_id)
        run = repo.read_run(run_id)
        fields = {'workflowId': run['workflow_id'], 'runId': run_id, 'status': status,
                  'updatedAt': run['updated_at'], 'error': error, 'stats': repo.run_stats(run_id)}
        if run['conversation_id']:
            publish(run['conversation_id'], 'workflow.run.updated', **fields)
        else:
            event_bus.publish({'type': 'workflow.run.updated', 'timestamp': now_ms(), **fields})

    def _reap(self, run_id: str) -> None:
        """Reclaim per-node worktrees once a run can no longer resume (branches are kept for merging)."""
        try:
            task = asyncio.get_running_loop().create_task(worktrees.cleanup(run_id))
        except RuntimeError:
            return
        self.reaping.add(task)
        task.add_done_callback(self.reaping.discard)

    def _notify(self, run: dict, node_id: str) -> None:
        attempts = repo.latest_nodes(run['id'])
        node = attempts[node_id]
        event_bus.publish({'type': 'workflow.node.updated', 'timestamp': now_ms(), 'workflowId': run['workflow_id'],
                           'runId': run['id'], 'nodeId': node_id, 'attempt': node['attempt'], 'node': node})
        current = repo.read_run(run['id'])['status']
        if current in RUNNING:
            status = 'waiting_approval' if any(a['status'] == 'waiting_approval' for a in attempts.values()) else 'running'
            if status != current:
                self._status(run['id'], status)

    def _launch(self, run_id: str, plan: Plan, node_id: str | None, override: dict | None = None) -> None:
        self._status(run_id, 'running')
        self.tasks[run_id] = asyncio.create_task(self._drive(run_id, plan, node_id, override))

    def _cancel_pending(self, run_id: str) -> None:
        with db_tx() as db:
            db.execute('''UPDATE workflow_node_runs SET status='cancelled',ended_at=? WHERE workflow_run_id=?
                AND status IN ('pending','queued')''', (now_ms(), run_id))

    def _edge_matches(self, edge, source_node, context: dict) -> bool:
        kind = source_node.data.kind
        out = context.get(edge.source) or {}
        if kind == 'condition':
            return out.get('branch') == edge.sourceHandle
        if kind == 'loop':
            return out.get('branch') == edge.sourceHandle
        if kind == 'human_gate':
            if not edge.sourceHandle:
                return True
            if source_node.data.gateMode == 'approve':
                return out.get('branch') == edge.sourceHandle
            selected = out.get('selected') or ([out['branch']] if out.get('branch') else [])
            return edge.sourceHandle in selected
        return True

    def _ready(self, key: str, plan: Plan, attempts: dict, context: dict) -> list[str] | None:
        edges = plan.incoming[key]
        if any(attempts[edge.source]['status'] not in SETTLED for edge in edges):
            return None
        return [edge.source for edge in edges if attempts[edge.source]['status'] == 'completed'
                and self._edge_matches(edge, plan.nodes[edge.source], context)]

    def _rewind_loop(self, run: dict, loop_id: str, plan: Plan) -> None:
        region = plan.loops[loop_id]
        with db_tx() as db:
            context = parse_json(db.execute('SELECT context_json FROM workflow_runs WHERE id=?', (run['id'],)).fetchone()[0], {})
            previous_loop = context.get(loop_id)
            current_iter = int(context.get(f'_loop_iter:{loop_id}') or 1)
            for key in region.body:
                context.pop(key, None)
                data = plan.nodes[key].data
                repo.add_attempt(db, run['id'], key, data.kind, data.agentId)
            context[f'_loop_iter:{loop_id}'] = current_iter + 1
            if previous_loop:
                context[f'_loop_prev:{loop_id}'] = previous_loop
            db.execute('UPDATE workflow_runs SET context_json=?,updated_at=? WHERE id=?',
                       (json.dumps(context, ensure_ascii=False), now_ms(), run['id']))
        for key in region.body:
            self._notify(run, key)

    async def _drive(self, run_id: str, plan: Plan, only: str | None, override: dict | None) -> None:
        active: dict[str, asyncio.Task] = {}
        self.nodes[run_id] = active
        try:
            while True:
                run = repo.read_run(run_id)
                attempts = repo.latest_nodes(run_id)
                context = parse_json(run['context_json'], {})
                skipped = False
                failed = next((a for key, a in attempts.items() if (only is None or only == key)
                               and a['status'] in ('failed', 'cancelled')), None)
                if run['status'] != 'paused' and run_id not in self.cancelling and not failed:
                    for key, attempt in attempts.items():
                        if key in active or attempt['status'] not in ('pending', 'queued') or (only and key != only):
                            continue
                        selected = [edge.source for edge in plan.incoming[key] if edge.source in context] if only else self._ready(key, plan, attempts, context)
                        if selected is None:
                            continue
                        if not only and plan.incoming[key] and not selected:
                            repo.finish(run_id, attempt['id'], 'skipped')
                            self._notify(run, key)
                            skipped = True
                        else:
                            active[key] = asyncio.create_task(self._execute(run, attempt, plan, selected, override, only is not None))
                if active:
                    done, _ = await asyncio.wait(tuple(active.values()), return_when=asyncio.FIRST_COMPLETED)
                    for key, task in list(active.items()):
                        if task in done:
                            active.pop(key)
                            if task.cancelled():
                                repo.finish(run_id, attempts[key]['id'], 'cancelled')
                                self._notify(run, key)
                            else:
                                task.result()
                                if not only and key in plan.loops:
                                    latest_ctx = parse_json(repo.read_run(run_id)['context_json'], {})
                                    latest_attempt = repo.latest_nodes(run_id)[key]
                                    if (latest_attempt['status'] == 'completed'
                                            and (latest_ctx.get(key) or {}).get('branch') == 'repeat'):
                                        self._rewind_loop(run, key, plan)
                    continue
                if run_id in self.cancelling:
                    self._cancel_pending(run_id)
                    self._status(run_id, 'cancelled')
                elif failed:
                    self._status(run_id, 'paused', failed['error'] or 'Node cancelled')
                elif run['status'] != 'paused':
                    if skipped:
                        continue
                    if any(a['status'] in ('pending', 'queued') for key, a in attempts.items() if only is None or key == only):
                        self._status(run_id, 'paused', 'Remaining nodes require an upstream result')
                        return
                    stale = self._mark_stale(run_id, plan, only) if only else False
                    self._status(run_id, 'paused' if stale else 'completed')
                return
        except asyncio.CancelledError:
            for task in active.values():
                task.cancel()
            await asyncio.gather(*active.values(), return_exceptions=True)
            with db_tx() as db:
                db.execute('''UPDATE workflow_node_runs SET status='interrupted',error='server_restarted',ended_at=?
                    WHERE workflow_run_id=? AND status IN ('pending','queued','running','waiting_approval')''', (now_ms(), run_id))
            self._status(run_id, 'interrupted', 'server_restarted')
            raise
        except Exception as exc:
            logger.exception('Workflow %s failed', run_id)
            for task in active.values():
                task.cancel()
            await asyncio.gather(*active.values(), return_exceptions=True)
            self._status(run_id, 'failed', str(exc))
        finally:
            self.cancelling.discard(run_id)
            self.tasks.pop(run_id, None)
            self.nodes.pop(run_id, None)

    def _mark_stale(self, run_id: str, plan: Plan, only: str) -> bool:
        attempts = repo.latest_nodes(run_id)
        descendants = [key for key, parents in plan.ancestors.items() if only in parents and key in attempts]
        for key in descendants:
            repo.finish(run_id, attempts[key]['id'], 'stale', output=parse_json(attempts[key]['output_json']))
        return bool(descendants)

    async def _execute(self, run: dict, attempt: dict, plan: Plan, incoming: list[str], override: dict | None,
                       debug: bool) -> None:
        if repo.read_run(run['id'])['status'] == 'paused':
            return
        key = attempt['node_id']
        node = plan.nodes[key]
        stored = parse_json(run['context_json'], {})
        input_data = parse_json(run['input_json'], {}) if override is None else override
        predecessors = {k: stored[k] for k in plan.ancestors[key] if k in stored}
        for loop_id, region in plan.loops.items():
            if key in region.body and key != loop_id and f'_loop_prev:{loop_id}' in stored:
                predecessors.setdefault(loop_id, stored[f'_loop_prev:{loop_id}'])
        values = {**predecessors, 'nodes': predecessors, 'input': input_data}
        upstream = [stored[k] for k in incoming]
        if key in plan.loops and attempt['attempt'] == 1:
            pass
        for loop_id, region in plan.loops.items():
            if key == region.target_id and f'_loop_prev:{loop_id}' in stored:
                upstream = [*upstream, stored[f'_loop_prev:{loop_id}']]
        scope = f"wf:{run['id']}:{plan.scopes.get(key, key)}"
        snapshot = {'input': input_data, 'allowTools': node.data.allowTools, 'sessionScopeKey': scope}
        if run.get('bot_member_json'):
            snapshot['botMember'] = parse_json(run['bot_member_json'], {})
        changed = lambda: self._notify(run, key)
        try:
            if node.data.kind == 'bot':
                members = self._resolve_node_bot_members(run, node)
                prompt = render_prompt(node.data.prompt or '', values, upstream, input_data)
                snapshot.update(prompt=prompt, botId=node.data.botId,
                                **({'targetKind': node.data.targetKind} if node.data.targetKind else {}))
                if not self._claim(attempt, snapshot):
                    return
                started = now_ms()
                first = not any(plan.nodes[k].data.kind in ('agent', 'bot') for k in plan.ancestors[key])
                attachments = input_data.get('attachmentIds', []) if first else []
                output = await self._execute_bots(run, {**attempt, 'attachmentIds': attachments}, node,
                                                  prompt, scope, changed, members, input_data)
                output['durationMs'] = now_ms() - started
            elif node.data.kind == 'agent':
                workspace = get_workspace_for_conversation(run['conversation_id'])
                if not workspace or os.path.realpath(get_effective_cwd(workspace)) != os.path.realpath(run['workspace_path']):
                    raise ValueError('Conversation workspace changed after the workflow started')
                prompt = render_prompt(node.data.prompt or '', values, upstream, input_data)
                if not any(plan.nodes[k].data.kind in ('agent', 'bot') for k in plan.ancestors[key]):
                    attempt = {**attempt, 'attachmentIds': input_data.get('attachmentIds', [])}
                snapshot['prompt'] = prompt
                if model_id := (node.data.modelId or '').strip():
                    snapshot['modelId'] = model_id
                if node.data.providerOptions is not None:
                    options = node.data.providerOptions.model_dump(exclude_none=True, exclude_unset=True)
                    options = {opt_key: value.strip() if isinstance(value, str) else value
                               for opt_key, value in options.items()}
                    if options := {opt_key: value for opt_key, value in options.items() if value}:
                        snapshot['providerOptions'] = options
                if run.get('conversation_id'):
                    with db_read() as db:
                        conv_row = db.execute(
                            'SELECT runtime_overrides_json FROM conversations WHERE id=?',
                            (run['conversation_id'],),
                        ).fetchone()
                    conv_overrides = parse_json(conv_row['runtime_overrides_json'], {}) if conv_row else {}
                    wf_nodes = (conv_overrides.get('workflowNodes') or {}).get(run['workflow_id']) if isinstance(conv_overrides, dict) else None
                    node_override = wf_nodes.get(key) if isinstance(wf_nodes, dict) else None
                    if isinstance(node_override, dict):
                        if override_model := str(node_override.get('modelId') or '').strip():
                            snapshot['modelId'] = override_model
                        if override_effort := str(node_override.get('reasoningEffort') or '').strip():
                            snapshot['providerOptions'] = {
                                **(snapshot.get('providerOptions') or {}),
                                'reasoningEffort': override_effort,
                            }
                if node.data.approvalMode:
                    snapshot['approvalMode'] = node.data.approvalMode
                lock_key = os.path.normcase(os.path.realpath(run['workspace_path']))
                tree = None
                if node.data.workspaceStrategy == 'worktree':
                    tree = await worktrees.create(run['id'], key, run['workspace_path'], attempt['attempt'])
                    snapshot['workspacePath'] = tree['path']
                    snapshot['worktreeBranch'] = tree['branch']
                    repo.set_worktree(attempt['id'], tree['path'])
                    lock = asyncio.Lock()  # the node owns a private checkout, so no shared write lease is needed
                else:
                    lock = self.workspace_locks.setdefault(lock_key, asyncio.Lock()) if node.data.allowTools else asyncio.Lock()
                with db_tx() as db:
                    db.execute("UPDATE workflow_node_runs SET status='queued' WHERE id=? AND status='pending'", (attempt['id'],))
                changed()
                async with lock, self._agent_slot():
                    if repo.read_run(run['id'])['status'] == 'paused':
                        return
                    if not debug and any(a['status'] in ('failed', 'cancelled') for a in repo.latest_nodes(run['id']).values()):
                        return
                    if not self._claim(attempt, snapshot):
                        return
                    started = now_ms()
                    spent: list[str] = []
                    try:
                        output = await execute_agent(run, attempt, node, prompt, scope, changed, run_ids=spent)
                    except AgentAborted:
                        raise
                    except Exception as exc:
                        fallback = node.data.fallbackAgentId
                        if not fallback:
                            raise
                        logger.warning('Node %s failed (%s); retrying with fallback agent %s', key, exc, fallback)
                        fallback_scope = f'{scope}:fallback'
                        repo.switch_agent(attempt['id'], fallback, {'sessionScopeKey': fallback_scope})
                        notice = (f'{prompt}\n\n[Fallback] The primary Agent failed with: {exc}\n'
                                  'Complete the task from the current workspace state.')
                        output = await execute_agent(run, attempt, node, notice, fallback_scope, changed,
                                                     agent_id=fallback, round_prefix='fallback-', run_ids=spent)
                        output['fallback'] = {'from': node.data.agentId, 'to': fallback, 'error': str(exc)}
                    if tree:
                        output.update(await worktrees.collect(tree))
                    output['durationMs'] = now_ms() - started
            elif node.data.kind == 'script':
                lock_key = os.path.normcase(os.path.realpath(run['workspace_path']))
                lock = self.workspace_locks.setdefault(lock_key, asyncio.Lock())
                with db_tx() as db:
                    db.execute("UPDATE workflow_node_runs SET status='queued' WHERE id=? AND status='pending'", (attempt['id'],))
                changed()
                async with lock:
                    if repo.read_run(run['id'])['status'] == 'paused':
                        return
                    if not debug and any(a['status'] in ('failed', 'cancelled') for a in repo.latest_nodes(run['id']).values()):
                        return
                    if not self._claim(attempt, snapshot):
                        return
                    started = now_ms()
                    output = await execute_script(run, attempt, node, values)
                    output['durationMs'] = now_ms() - started
            elif node.data.kind == 'human_gate':
                if not self._claim(attempt, snapshot):
                    return
                started = now_ms()
                output = await execute_human_gate(run, attempt, node, values, upstream, changed, self.gate_events)
                output['durationMs'] = now_ms() - started
            elif node.data.kind == 'sub_workflow':
                if not self._claim(attempt, snapshot):
                    return
                started = now_ms()
                enclosing_loop = next((lid for lid, reg in plan.loops.items() if key in reg.body), None)
                loop_iter = int(stored.get(f'_loop_iter:{enclosing_loop}') or 1) if enclosing_loop else 1
                output = await self._execute_sub_workflow(run, attempt, node, values, upstream, input_data,
                                                          changed, loop_iter)
                output['durationMs'] = now_ms() - started
            else:
                if not self._claim(attempt, snapshot):
                    return
                started = now_ms()
                loop_iter = int(stored.get(f'_loop_iter:{key}') or 1)
                output = execute_value(node, run, input_data, values, upstream,
                                       iteration=loop_iter, max_iterations=node.data.maxIterations)
                output['durationMs'] = now_ms() - started
            repo.finish(run['id'], attempt['id'], 'completed', output=output)
        except Exception as exc:
            repo.finish(run['id'], attempt['id'], 'failed', error=str(exc))
        changed()

    def _freeze_workflow_bot_snapshots(
        self,
        db,
        workflow: dict,
        *,
        single_node: str | None = None,
        root_run_id: str | None = None,
        conversation_id: str | None = None,
    ) -> dict[str, dict]:
        from app.services import bot_groups, bot_identity

        snapshots: dict[str, dict] = {}
        agents = {row[0] for row in db.execute('SELECT id FROM agents')}

        def visit(wf: dict, *, only: str | None = None, stack: tuple[str, ...] = ()) -> None:
            wf_id = wf['id']
            if wf_id in stack or len(stack) >= 6:
                return
            next_stack = (*stack, wf_id)
            for raw_node in wf.get('nodes') or ():
                if only is not None and raw_node.get('id') != only:
                    continue
                data = raw_node.get('data') or {}
                kind = data.get('kind')
                nid = raw_node.get('id')
                if kind == 'sub_workflow':
                    sub_id = (data.get('subWorkflowId') or '').strip()
                    if sub_id and sub_id not in next_stack:
                        try:
                            child_wf = repo.get_workflow(sub_id, transaction=db)
                        except LookupError:
                            continue
                        visit(child_wf, stack=next_stack)
                elif kind == 'bot':
                    snap_key = f'{wf_id}:{nid}'
                    if snap_key in snapshots:
                        continue
                    try:
                        ref_kind, resolved_id = bot_identity.resolve_bot_reference(
                            db, data.get('botId'), target_kind=data.get('targetKind'),
                        )
                        if ref_kind == 'group':
                            group = bot_groups.resolve_bot(db, resolved_id, target_kind='group')
                            frozen_members = []
                            for m in group['members']:
                                if m.get('missing'):
                                    raise ValueError(f"群成员「{m.get('name') or m['id']}」已缺失，请修复或更换群聊来源")
                                ctx = bot_identity.resolve_bot_identity(
                                    db,
                                    bot_id=m['id'],
                                    entry_kind='workflow_group_member',
                                    conversation_id=conversation_id,
                                    root_run_id=root_run_id,
                                    node_path=snap_key,
                                    workflow_id=wf_id,
                                    node_id=nid,
                                    persist_audit=True,
                                )
                                if ctx.workflow_id:
                                    child_wf = repo.get_workflow(ctx.workflow_id, transaction=db)
                                    Plan(Graph.model_validate(child_wf), agents, workflow_id=ctx.workflow_id,
                                         workflow_loader=lambda wid: repo.get_workflow(wid, transaction=db),
                                         call_stack=next_stack)
                                    visit(child_wf, stack=next_stack)
                                elif not ctx.agent_id or ctx.agent_id not in agents:
                                    raise ValueError(f"群成员「{ctx.bot_name}」的 Agent 已不可用")
                                frozen_members.append(bot_groups.execution_identity(ctx.to_snapshot_dict()))
                            snapshots[snap_key] = {'targetKind': 'group', 'botId': resolved_id, 'members': frozen_members}
                        else:
                            ctx = bot_identity.resolve_bot_identity(
                                db,
                                bot_id=resolved_id,
                                entry_kind='workflow_node',
                                conversation_id=conversation_id,
                                root_run_id=root_run_id,
                                node_path=snap_key,
                                workflow_id=wf_id,
                                node_id=nid,
                                persist_audit=True,
                            )
                            if ctx.workflow_id:
                                child_wf = repo.get_workflow(ctx.workflow_id, transaction=db)
                                Plan(Graph.model_validate(child_wf), agents, workflow_id=ctx.workflow_id,
                                     workflow_loader=lambda wid: repo.get_workflow(wid, transaction=db),
                                     call_stack=next_stack)
                                visit(child_wf, stack=next_stack)
                            elif not ctx.agent_id or ctx.agent_id not in agents:
                                raise ValueError(f"Bot「{ctx.bot_name}」的 Agent 已不可用")
                            snapshots[snap_key] = {
                                'targetKind': 'bot',
                                'botId': resolved_id,
                                'members': [bot_groups.execution_identity(ctx.to_snapshot_dict())],
                            }
                    except Exception as exc:
                        snapshots[snap_key] = {'error': str(exc)}

        visit(workflow, only=single_node)
        return snapshots

    def _root_bot_snapshots(self, run: dict) -> dict[str, dict]:
        current_id = run['id']
        parent_id = run.get('parent_workflow_run_id')
        with db_read() as db:
            while parent_id:
                row = db.execute(
                    'SELECT id, parent_workflow_run_id, bot_snapshots_json FROM workflow_runs WHERE id=?',
                    (parent_id,),
                ).fetchone()
                if not row:
                    break
                current_id = row['id']
                parent_id = row['parent_workflow_run_id']
            root_row = db.execute(
                'SELECT bot_snapshots_json FROM workflow_runs WHERE id=?', (current_id,),
            ).fetchone()
        return parse_json(root_row['bot_snapshots_json'], {}) if root_row and root_row['bot_snapshots_json'] else {}

    def _verify_resumable_bot_snapshots(self, run: dict, attempts: dict[str, dict], single: str | None) -> None:
        from app.services import bot_identity

        snapshots = self._root_bot_snapshots(run)
        if not snapshots:
            return
        with db_read() as db:
            for key, attempt in attempts.items():
                if single and key != single:
                    continue
                if attempt['status'] in SETTLED:
                    continue
                entry = snapshots.get(f"{run['workflow_id']}:{key}")
                if not entry or entry.get('error'):
                    continue
                for raw_member in entry.get('members') or ():
                    ctx = bot_identity.ResolvedBotContext.from_snapshot_dict(raw_member)
                    ok, reason = bot_identity.verify_live_memory_access(db, ctx)
                    if not ok:
                        raise repo.Conflict(reason or 'Bot 长期记忆授权已变更，请重新发起编排')

    def _resolve_node_bot_members(self, run: dict, node) -> list[dict]:
        from app.services import bot_groups, bot_identity

        snap_key = f"{run['workflow_id']}:{node.id}"
        snapshots = self._root_bot_snapshots(run)
        if snap_key in snapshots:
            entry = snapshots[snap_key]
            if entry.get('error'):
                raise ValueError(entry['error'])
            members = list(entry.get('members') or ())
            with db_read() as db:
                for raw_member in members:
                    ctx = bot_identity.ResolvedBotContext.from_snapshot_dict(raw_member)
                    ok, reason = bot_identity.verify_live_memory_access(db, ctx)
                    if not ok:
                        raise ValueError(reason or 'Bot 长期记忆或授权已变更，请重新发起编排')
            return members

        # Fallback for legacy runs without bot_snapshots_json
        with db_tx() as db:
            ref_kind, resolved_id = bot_identity.resolve_bot_reference(
                db, node.data.botId, target_kind=node.data.targetKind,
            )
            if ref_kind == 'group':
                group = bot_groups.resolve_bot(db, resolved_id, target_kind='group')
                result = []
                for m in group['members']:
                    if m.get('missing'):
                        raise ValueError(f"群成员「{m.get('name') or m['id']}」已缺失，请修复来源")
                    ctx = bot_identity.resolve_bot_identity(
                        db,
                        bot_id=m['id'],
                        entry_kind='workflow_group_member',
                        conversation_id=run.get('conversation_id'),
                        root_run_id=run['id'],
                        node_path=snap_key,
                        workflow_id=run['workflow_id'],
                        node_id=node.id,
                        persist_audit=True,
                    )
                    result.append(bot_groups.execution_identity(ctx.to_snapshot_dict()))
                return result
            ctx = bot_identity.resolve_bot_identity(
                db,
                bot_id=resolved_id,
                entry_kind='workflow_node',
                conversation_id=run.get('conversation_id'),
                root_run_id=run['id'],
                node_path=snap_key,
                workflow_id=run['workflow_id'],
                node_id=node.id,
                persist_audit=True,
            )
            return [bot_groups.execution_identity(ctx.to_snapshot_dict())]

    def _ancestor_chain(self, run: dict) -> tuple[str, ...]:
        chain = [run['workflow_id']]
        parent_id = run.get('parent_workflow_run_id')
        with db_read() as db:
            while parent_id:
                row = db.execute('SELECT workflow_id, parent_workflow_run_id FROM workflow_runs WHERE id=?',
                                 (parent_id,)).fetchone()
                if not row:
                    break
                chain.append(row['workflow_id'])
                parent_id = row['parent_workflow_run_id']
        return tuple(reversed(chain))

    async def _execute_bots(self, run, attempt, node, prompt, scope, changed, members, input_data) -> dict:
        replies, artifacts, usage = [], [], {}
        lock_key = os.path.normcase(os.path.realpath(run['workspace_path']))
        for index, member in enumerate(members):
            workspace = get_workspace_for_conversation(run['conversation_id'])
            if not workspace or os.path.normcase(os.path.realpath(get_effective_cwd(workspace))) != lock_key:
                raise ValueError('Conversation workspace changed after the workflow started')
            peer_text = '\n\n'.join(f"[{r['name']}] {r['text']}" for r in replies)
            task = prompt + ('\n\n群内已有回复（仅供参考）\n' + peer_text if peer_text else '')
            if member.get('workflowId'):
                # A published Bot keeps its own graph. Never hold a worker slot while waiting for a child.
                child = node.model_copy(update={
                    'id': f'{node.id}:bot:{index}',
                    'data': node.data.model_copy(update={'subWorkflowId': member['workflowId'], 'subWorkflowInput': None}),
                })
                result = await self._execute_sub_workflow(
                    run, attempt, child, {}, [],
                    {**input_data, 'text': task, 'attachmentIds': attempt['attachmentIds']},
                    changed, attempt['attempt'], bot_member=member)
            else:
                member_scope = f"{scope}:bot:{member['id']}"
                lock = self.workspace_locks.setdefault(lock_key, asyncio.Lock()) if node.data.allowTools else asyncio.Lock()
                async with lock, self._agent_slot():
                    repo.switch_agent(attempt['id'], member['agentId'],
                                      {'sessionScopeKey': member_scope, 'botMember': member})
                    result = await execute_agent(run, attempt, node, task, member_scope, changed,
                                                 agent_id=member['agentId'], round_prefix=f'bot{index}')
            replies.append({'id': member['id'], 'name': member['name'], 'text': result['text']})
            artifacts.extend(result.get('artifactIds', []))
            for key, amount in result.get('usage', {}).items():
                usage[key] = usage.get(key, 0) + amount
        text = replies[0]['text'] if len(replies) == 1 else '\n\n'.join(
            f"[{r['name']}] {r['text']}" for r in replies)
        return {'text': text, 'json': {'members': replies}, 'artifactIds': list(dict.fromkeys(artifacts)), 'usage': usage}

    async def _execute_sub_workflow(self, run: dict, attempt: dict, node, values: dict,
                                    upstream: list[dict], input_data: dict, changed, loop_iter: int, *,
                                    bot_member: dict | None = None) -> dict:
        sub_id = (node.data.subWorkflowId or '').strip()
        if not sub_id:
            raise ValueError('Sub-workflow target is empty')
        call_stack = self._ancestor_chain(run)
        if sub_id in call_stack:
            raise ValueError(f'Recursive sub-workflow cycle detected involving {sub_id}')
        raw_input = (node.data.subWorkflowInput or '').strip()
        if raw_input:
            rendered = render(raw_input, values).strip()
            try:
                parsed = json.loads(rendered)
                child_input = parsed if isinstance(parsed, dict) else {'text': str(parsed), 'value': parsed}
            except json.JSONDecodeError:
                child_input = {'text': rendered}
        else:
            joined = '\n\n'.join(o.get('text', '') for o in upstream if o.get('text'))
            child_input = {**input_data, **({'text': joined} if joined else {})}

        # Reuse an unfinished child run across parent resume attempts so checkpoints inside the child are preserved.
        token = f"subwf:{run['id']}:{node.id}:i{loop_iter}"
        with db_read() as db:
            prior_child = db.execute('SELECT id, status FROM workflow_runs WHERE idempotency_key=?', (token,)).fetchone()
        if prior_child and prior_child['status'] in ('paused', 'failed', 'interrupted'):
            child_run_id = prior_child['id']
            self.control(sub_id, child_run_id, 'resume', None, None)
        elif prior_child and prior_child['status'] == 'cancelled':
            child_run_id = self.start(sub_id, f"subwf:{attempt['id']}:{node.id}", child_input, bot_member=bot_member,
                                      conversation_id=run['conversation_id'],
                                      trigger_type='sub_workflow', parent_run_id=run['id'], call_stack=call_stack)
        else:
            child_run_id = self.start(sub_id, token, child_input, conversation_id=run['conversation_id'],
                                      bot_member=bot_member,
                                      trigger_type='sub_workflow', parent_run_id=run['id'], call_stack=call_stack)
        try:
            while True:
                child = repo.read_run(child_run_id)
                child_status = child['status']
                if child_status == 'completed':
                    break
                if child_status in ('failed', 'cancelled', 'interrupted', 'paused'):
                    raise ValueError(child['error'] or f'Sub-workflow {sub_id} ended with status {child_status}')
                if child_status == 'waiting_approval':
                    with db_tx() as db:
                        switched = db.execute(
                            "UPDATE workflow_node_runs SET status='waiting_approval' WHERE id=? AND status='running'",
                            (attempt['id'],),
                        ).rowcount
                    if switched:
                        changed()
                else:
                    with db_tx() as db:
                        switched = db.execute(
                            "UPDATE workflow_node_runs SET status='running' WHERE id=? AND status='waiting_approval'",
                            (attempt['id'],),
                        ).rowcount
                    if switched:
                        changed()
                await asyncio.sleep(0.1)
            if child_task := self.tasks.get(child_run_id):
                await asyncio.shield(child_task)
        except asyncio.CancelledError:
            try:
                self.control(sub_id, child_run_id, 'cancel', None, None)
            except (LookupError, repo.Conflict):
                pass
            if child_task := self.tasks.get(child_run_id):
                await asyncio.gather(child_task, return_exceptions=True)
            raise

        child_snap = parse_json(child['graph_snapshot_json'], {})
        child_ctx = parse_json(child['context_json'], {})
        out_ids = [n['id'] for n in child_snap.get('nodes', ()) if (n.get('data') or {}).get('kind') == 'output']
        if not out_ids:
            child_nodes = child_snap.get('nodes', ())
            loops = {n['id'] for n in child_nodes if n['data']['kind'] == 'loop'}
            sources = {edge['source'] for edge in child_snap.get('edges', ())
                       if edge['source'] not in loops or edge.get('sourceHandle') != 'repeat'}
            out_ids = [n['id'] for n in child_nodes if n['id'] not in sources]
        out_results = [child_ctx[nid] for nid in out_ids if nid in child_ctx]
        text = '\n\n'.join(o.get('text', '') for o in out_results if o.get('text'))
        artifacts = list(dict.fromkeys(a for o in out_results for a in o.get('artifactIds', ())))
        stats = repo.run_stats(child_run_id)
        return {'text': text, 'subWorkflowId': sub_id, 'subWorkflowRunId': child_run_id,
                'artifactIds': artifacts, 'usage': stats['usage'],
                'json': {'subWorkflowId': sub_id, 'runId': child_run_id, 'text': text, 'outputs': out_results}}

    def _claim(self, attempt: dict, snapshot: dict) -> bool:
        digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
        return repo.claim(attempt['id'], snapshot, digest)


workflow_engine = WorkflowEngine()
