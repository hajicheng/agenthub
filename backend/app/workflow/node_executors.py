import asyncio
import json
import logging
import re

from app.services.schema_validation import validation_error

from app.db.client import db_read, db_tx, parse_json, row_to_message
from app.ids import new_message_id
from app.runner.agent_runner import agent_runner
from app.runner.run_queue import now_ms, publish
from app.services.artifact_service import create_artifact, get_artifact
from app.services.security import find_banned_pattern, sandbox_command_error
from app.tools.command_scope import CommandProcess, command_scopes
from app.tools.types import ToolContext
from app.workflow import repository as repo
from app.workflow.graph_validator import Node
from app.workflow.template_eval import evaluate, render, render_shell_command

logger = logging.getLogger(__name__)
PHASE_CLEANUP_TIMEOUT_SECONDS = 5.0
SUSPENDED_AGENT_STATES = {'waiting_signal', 'paused'}


async def _abort_and_wait(run_id: str) -> None:
    agent_runner.abort(run_id)
    try:
        await asyncio.wait_for(agent_runner.wait_for_phase(run_id), timeout=PHASE_CLEANUP_TIMEOUT_SECONDS)
    except TimeoutError:
        logger.warning('Timed out waiting for workflow agent run %s to stop', run_id)


class AgentAborted(ValueError):
    """The agent run was aborted on purpose; fallbacks must not override that decision."""


class Budget:
    def __init__(self, seconds: float):
        self.remaining = seconds


def _text(value) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


_FENCE = re.compile(r'```(?:json)?\s*(.*?)```', re.S | re.I)


def extract_json(text: str):
    """Parse the whole text as JSON, falling back to the first fenced block. Raises ValueError."""
    candidates = [text.strip(), *(m.group(1).strip() for m in _FENCE.finditer(text))]
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    raise ValueError('Output is not valid JSON')


def schema_error(schema: dict, text: str):
    """Return (error, value). error is None when the text satisfies the schema."""
    try:
        value = extract_json(text)
    except ValueError as exc:
        return str(exc), None
    if error := validation_error(schema, value):
        return error[:500], None
    return None, value


def sum_usage(run_ids: list[str]) -> dict:
    totals: dict[str, float] = {}
    with db_read() as db:
        for run_id in run_ids:
            row = db.execute('SELECT usage FROM agent_runs WHERE id=?', (run_id,)).fetchone()
            usage = parse_json(row[0], None) if row and row[0] else None
            for key, value in (usage.items() if isinstance(usage, dict) else ()):
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    totals[key] = totals.get(key, 0) + value
    return totals


async def _run_round(run: dict, attempt: dict, agent_id: str, prompt: str, budget: Budget, changed,
                     round_key: str | None, run_ids: list[str], schema: dict | None) -> str:
    input_data = parse_json(run.get('input_json'), {})
    trigger_message_id = input_data.get('triggerMessageId') if isinstance(input_data, dict) else None
    run_id = agent_runner.start_workflow_node(node_run_id=attempt['id'], agent_id=agent_id,
                                             conversation_id=run['conversation_id'], prompt=prompt,
                                             attachment_ids=attempt.get("attachmentIds"), round_key=round_key,
                                             output_schema=schema, trigger_message_id=trigger_message_id)
    run_ids.append(run_id)  # recorded immediately so failed/timed-out rounds still count toward usage
    changed()
    loop = asyncio.get_running_loop()
    last_tick = loop.time()
    last_state = 'running'
    try:
        while True:
            with db_read() as db:
                state = db.execute('SELECT state,error FROM agent_runs WHERE id=?', (run_id,)).fetchone()
            if state['state'] in ('complete', 'aborted', 'failed', 'interrupted') or (
                state['state'] == 'paused' and state['error']
            ):
                break
            now = loop.time()
            suspended = state['state'] in SUSPENDED_AGENT_STATES
            if last_state not in SUSPENDED_AGENT_STATES and not suspended:
                budget.remaining -= now - last_tick
            last_tick = now
            if state['state'] != last_state:
                status = 'waiting_approval' if state['state'] == 'waiting_signal' else 'running'
                with db_tx() as db:
                    db.execute('UPDATE workflow_node_runs SET status=? WHERE id=?', (status, attempt['id']))
                changed()
                last_state = state['state']
            if budget.remaining <= 0 and not suspended:
                await _abort_and_wait(run_id)
                raise ValueError('Node execution timed out')
            await asyncio.sleep(0.1)
        await agent_runner.wait_for_phase(run_id)
    except asyncio.CancelledError:
        await _abort_and_wait(run_id)
        raise
    if state['state'] in ('aborted', 'paused'):
        raise AgentAborted(state['error'] or 'Agent run was aborted')
    if state['state'] != 'complete':
        raise ValueError(state['error'] or f"Agent run ended with status {state['state']}")
    return run_id


def _collect(run_id: str) -> tuple[str, list[str]]:
    with db_read() as db:
        parts = [part for row in db.execute("SELECT parts FROM messages WHERE run_id=? AND role='agent' ORDER BY created_at, rowid", (run_id,))
                 for part in parse_json(row[0], [])]
    return ('\n'.join(part['content'] for part in parts if part['type'] == 'text'),
            [part['artifactId'] for part in parts if part['type'] == 'artifact_ref'])


async def execute_agent(run: dict, attempt: dict, node: Node, prompt: str, scope: str, changed, *,
                        agent_id: str | None = None, round_prefix: str = '',
                        run_ids: list[str] | None = None) -> dict:
    agent_id = agent_id or node.data.agentId
    budget = Budget(node.data.timeoutSeconds)
    run_ids = [] if run_ids is None else run_ids  # shared with the caller so fallback keeps the full bill
    schema = node.data.outputSchema
    await _run_round(run, attempt, agent_id, prompt, budget, changed, round_prefix or None, run_ids, schema)
    text, artifact_ids = _collect(run_ids[-1])
    retries, value, error = 0, None, None
    while schema is not None:
        with db_read() as db:
            submitted = db.execute("SELECT structured_output_json FROM agent_runs WHERE id=?", (run_ids[-1],)).fetchone()
        if submitted[0] is not None:
            value = json.loads(submitted[0])
            break
        error, value = schema_error(schema, text)
        if error is None:
            break
        if retries >= node.data.schemaRetries:
            raise ValueError(f'Output failed schema validation after {retries} correction(s): {error}')
        retries += 1
        # Built-in adapters run workflow nodes without history, so the correction must be self-contained.
        correction = (f'Original task:\n{prompt}\n\nYour previous reply:\n{text[:8000]}\n\n'
                      f'It did not satisfy the required JSON Schema. Problem: {error}\n'
                      f'Schema:\n{json.dumps(schema, ensure_ascii=False)}\n'
                      'Reply again with only the corrected JSON.')
        await _run_round(run, attempt, agent_id, correction, budget, changed, f'{round_prefix}fix{retries}', run_ids, schema)
        text, more = _collect(run_ids[-1])
        artifact_ids += more
    with db_read() as db:
        session = db.execute('''SELECT id FROM provider_sessions WHERE conversation_id=? AND agent_id=?
            AND session_scope_key=? AND status='active' ''',
                             (run['conversation_id'], agent_id, scope)).fetchone()
    if session:
        with db_tx() as db:
            db.execute('UPDATE workflow_node_runs SET provider_session_id=? WHERE id=?', (session['id'], attempt['id']))
    result = {'text': text, 'artifactIds': list(dict.fromkeys(artifact_ids))}
    if schema is not None:
        result['json'] = value
        result['schemaRetries'] = retries
    else:
        try:
            result['json'] = json.loads(text)
        except json.JSONDecodeError:
            pass
    result['usage'] = sum_usage(run_ids)
    return result


def execute_value(node: Node, run: dict, input_data: dict, values: dict, upstream: list[dict], *,
                  iteration: int = 1, max_iterations: int = 1) -> dict:
    if node.data.kind == 'start':
        return {'text': _text(input_data.get('text', input_data)), 'json': input_data}
    if node.data.kind == 'condition':
        decision = evaluate(node.data.expression or 'False', values)
        return {'text': str(decision).lower(), 'json': decision, 'branch': 'true' if decision else 'false'}
    if node.data.kind == 'loop':
        loop_values = {**values, 'loop': {'iteration': iteration, 'maxIterations': max_iterations}}
        should_repeat = iteration < max_iterations and evaluate(node.data.expression or 'False', loop_values)
        branch = 'repeat' if should_repeat else 'exit'
        text = '\n\n'.join(o.get('text', '') for o in upstream if o.get('text')) or branch
        ids = list(dict.fromkeys(a for o in upstream for a in o.get('artifactIds', [])))
        return {'text': text, 'branch': branch, 'iteration': iteration, 'maxIterations': max_iterations,
                'json': {'branch': branch, 'iteration': iteration, 'maxIterations': max_iterations},
                'artifactIds': ids}
    text = render(node.data.prompt, values) if node.data.prompt else '\n\n'.join(o.get('text', '') for o in upstream)
    ids = list(dict.fromkeys(a for output in upstream for a in output.get('artifactIds', [])))
    conversation_id = run['conversation_id']
    parts = [{'type': 'text', 'content': text}]
    output_format = node.data.outputFormat
    if node.data.outputType == 'artifact' and output_format == 'ppt':
        if not any((get_artifact(aid) or {}).get('type') == 'ppt' for aid in ids):
            raise ValueError('PPT output requires a presentation artifact from an upstream Agent')
    elif node.data.outputType == 'artifact':
        if output_format == 'html':
            art_type = 'web_app'
            content = {'type': 'web_app', 'entry': 'index.html', 'files': {'index.html': text}}
        else:
            art_type = 'document'
            markdown = f'```text\n{text}\n```' if output_format == 'code' else text
            content = {'type': 'document', 'format': 'markdown', 'content': markdown}
        with db_read() as db:
            owner = parse_json(db.execute('SELECT agent_ids FROM conversations WHERE id=?', (conversation_id,)).fetchone()[0], [])[0]
        artifact = create_artifact(conversation_id=conversation_id, art_type=art_type, title=node.data.title,
                                   content=content, created_by_agent_id=owner)
        ids.append(artifact['id'])
        publish(conversation_id, 'artifact.create', artifact=artifact)
    parts.extend({'type': 'artifact_ref', 'artifactId': aid} for aid in ids)
    message_id = new_message_id()
    with db_tx() as db:
        db.execute('''INSERT INTO messages(id,conversation_id,role,parts,status,run_id,created_at)
            VALUES(?,?,'system',?,'complete',?,?)''', (message_id, conversation_id, json.dumps(parts), run['id'], now_ms()))
        message = row_to_message(db.execute('SELECT * FROM messages WHERE id=?', (message_id,)).fetchone())
    publish(conversation_id, 'message.added', message=message)
    return {'text': text, 'artifactIds': ids}


async def execute_script(run: dict, attempt: dict, node: Node, values: dict) -> dict:
    raw_command = (node.data.command or '').strip()
    if not raw_command:
        raise ValueError('Script command is empty')
    # Check both raw template and shell-escaped command against banned/sandbox escape rules
    if banned := find_banned_pattern(raw_command):
        raise ValueError(f'Script blocked by security policy: {banned.pattern}')
    if error := sandbox_command_error(raw_command, run['workspace_mode']):
        raise ValueError(error)
    command = render_shell_command(raw_command, values).strip()
    if not command:
        raise ValueError('Script command evaluated to empty string')
    if banned := find_banned_pattern(command):
        raise ValueError(f'Script blocked by security policy: {banned.pattern}')
    if error := sandbox_command_error(command, run['workspace_mode']):
        raise ValueError(error)
    input_obj = values.get('input') if isinstance(values.get('input'), dict) else {}
    extra_env = {
        'WORKFLOW_RUN_ID': str(run['id']),
        'WORKFLOW_NODE_ID': str(node.id),
        'WORKFLOW_INPUT_TEXT': str(input_obj.get('text', ''))[:65536],
        'WORKFLOW_INPUT_JSON': json.dumps(input_obj, ensure_ascii=False)[:65536],
        'WORKFLOW_CONTEXT_JSON': json.dumps(values.get('nodes') or {}, ensure_ascii=False)[:65536],
    }
    scope_id = attempt['id']
    abort_event = asyncio.Event()
    message_id = new_message_id()
    ctx = ToolContext(conversation_id=run['conversation_id'] or '', workspace_path=run['workspace_path'],
                      agent_id='workflow_script', run_id=scope_id, abort_event=abort_event,
                      message_id=message_id if run['conversation_id'] else None, call_id=scope_id)
    process = CommandProcess(command, run['workspace_path'], float(node.data.timeoutSeconds), ctx, extra_env=extra_env)
    try:
        await process.start()
        result = await process.foreground()
    except asyncio.CancelledError:
        abort_event.set()
        command_scopes.request_cancel(scope_id, 'abort')
        if process.task:
            try:
                await asyncio.wait_for(asyncio.shield(process.task), timeout=PHASE_CLEANUP_TIMEOUT_SECONDS)
            except TimeoutError:
                logger.warning('Timed out waiting for workflow script %s to stop; killing process tree', scope_id)
                await process.kill()
        raise
    finally:
        command_scopes.release(scope_id)
    val = result.value or {}
    exit_code = val.get('exitCode')
    stdout = val.get('stdout', '')
    stderr = val.get('stderr', '')
    if val.get('timedOut'):
        raise ValueError(result.error or 'Script execution timed out')
    if val.get('aborted'):
        raise AgentAborted(result.error or 'Script execution was aborted')
    if node.data.failOnNonZero and (exit_code is None or exit_code != 0):
        detail = (stderr or stdout).strip()[:500]
        raise ValueError(f'Script exited with code {exit_code}' + (f': {detail}' if detail else ''))
    combined = '\n'.join(part for part in (stdout.rstrip(), stderr.rstrip()) if part)
    payload = {'exitCode': exit_code, 'stdout': stdout, 'stderr': stderr,
               'elapsedMs': val.get('elapsedMs', 0), 'logId': val.get('logId')}
    return {'text': combined, 'exitCode': exit_code, 'stdout': stdout, 'stderr': stderr,
            'logId': val.get('logId'), 'json': payload}


async def execute_human_gate(run: dict, attempt: dict, node: Node, values: dict, upstream: list[dict],
                             changed, gate_events: dict[str, asyncio.Event]) -> dict:
    prompt_tpl = (node.data.gatePrompt or '').strip()
    question_text = render(prompt_tpl, values) if prompt_tpl else (
        node.data.description.strip() or f'请确认人工关卡：{node.data.title}'
    )
    context_preview = '\n\n'.join(o.get('text', '') for o in upstream if o.get('text'))[:4000]
    gate_id = f"gate_{attempt['id']}"
    payload: dict = {
        'id': gate_id,
        'kind': 'human_gate',
        'runId': attempt['id'],
        'workflowRunId': run['id'],
        'nodeId': node.id,
        'title': node.data.title,
        'gateMode': node.data.gateMode,
        'prompt': question_text,
        'contextPreview': context_preview,
        'multiSelect': bool(node.data.gateMultiSelect),
        'status': 'pending',
        'createdAt': now_ms(),
    }
    if node.data.gateMode == 'choice':
        payload['questions'] = [{
            'header': node.data.title,
            'question': question_text,
            'multiSelect': bool(node.data.gateMultiSelect),
            'options': [{'label': opt.label.strip(), 'description': opt.description}
                        for opt in node.data.gateOptions if opt.label.strip()],
        }]
    else:
        payload['toolName'] = f'人工审批 · {node.data.title}'
        payload['args'] = {'prompt': question_text, **({'upstreamPreview': context_preview} if context_preview else {})}
        payload['allowEdits'] = False

    waiter = gate_events.setdefault(attempt['id'], asyncio.Event())
    waiter.clear()
    repo.open_gate(attempt['id'], payload)
    if run['conversation_id']:
        publish(run['conversation_id'], 'workflow.gate.pending', workflowId=run['workflow_id'],
                runId=run['id'], nodeId=node.id, gate=payload)
    changed()
    try:
        while True:
            with db_read() as db:
                row = db.execute('SELECT gate_json FROM workflow_node_runs WHERE id=?', (attempt['id'],)).fetchone()
            gate = parse_json(row[0], None) if row and row[0] else {}
            if gate.get('status') == 'resolved':
                break
            try:
                await asyncio.wait_for(waiter.wait(), timeout=0.5)
            except TimeoutError:
                pass
            waiter.clear()
    finally:
        gate_events.pop(attempt['id'], None)

    resolution = gate.get('resolution') or {}
    decision = resolution.get('decision')
    note = (resolution.get('note') or '').strip()
    if node.data.gateMode == 'approve':
        approved = decision == 'approve'
        branch = 'approve' if approved else 'reject'
        summary = note or ('approved' if approved else 'rejected')
        return {'text': summary, 'branch': branch, 'approved': approved,
                'json': {'approved': approved, 'decision': branch, 'note': note or None}}
    selected: list[str] = resolution.get('selectedLabels') or []
    branch = selected[0] if selected else ''
    summary = ', '.join(selected) + (f' ({note})' if note else '')
    return {'text': summary, 'branch': branch, 'selected': selected,
            'json': {'selected': selected, 'choice': branch, 'note': note or None}}
