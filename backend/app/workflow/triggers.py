"""Cron scheduler, Webhook trigger, and IM `/workflow` slash command handler (Spec 24 Phase 3)."""
import asyncio
import hashlib
import hmac
import logging
import re
import time
from datetime import datetime
from typing import Any
from uuid import uuid4

from app.db.client import db_read, db_tx
from app.ids import new_message_id
from app.services.event_bus import event_bus
from app.workflow import repository as repo
from app.workflow.cron import CronSchedule
from app.workflow.workflow_engine import workflow_engine

logger = logging.getLogger(__name__)
_WORKFLOW_CMD_RE = re.compile(r'^/workflow(?:\s+([\s\S]*))?$', re.I)


class WorkflowScheduler:
    """Polls scheduled workflows every 15s and fires matching 5-field cron schedules once per minute."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._stopped = asyncio.Event()

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stopped.clear()
        self._task = asyncio.create_task(self._loop())

    async def shutdown(self) -> None:
        self._stopped.set()
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _loop(self) -> None:
        while not self._stopped.is_set():
            try:
                self.tick(datetime.now())
            except Exception:
                logger.exception('Workflow cron scheduler tick failed')
            try:
                await asyncio.wait_for(self._stopped.wait(), timeout=15.0)
            except TimeoutError:
                pass

    def tick(self, now: datetime) -> list[str]:
        minute_epoch = int(now.replace(second=0, microsecond=0).timestamp() * 1000)
        launched: list[str] = []
        for wf in repo.list_workflows():
            cron_exprs = [
                (node.get('data') or {}).get('cronExpression', '').strip()
                for node in wf.get('nodes', ())
                if (node.get('data') or {}).get('kind') == 'start'
                and (node.get('data') or {}).get('triggerType') == 'schedule'
                and (node.get('data') or {}).get('cronExpression', '').strip()
            ]
            if not cron_exprs:
                continue
            if wf.get('lastScheduledAt') and wf['lastScheduledAt'] >= minute_epoch:
                continue
            matched = False
            for expr in cron_exprs:
                try:
                    if CronSchedule(expr).matches(now):
                        matched = True
                        break
                except ValueError:
                    continue
            if not matched:
                continue
            with db_tx() as db:
                db.execute('BEGIN IMMEDIATE')
                active_scheduled = db.execute(
                    '''SELECT 1 FROM workflow_runs WHERE workflow_id=? AND trigger_type='schedule'
                       AND status IN ('queued','running','waiting_approval') LIMIT 1''',
                    (wf['id'],),
                ).fetchone()
                if active_scheduled:
                    continue
                claimed = db.execute(
                    'UPDATE workflows SET last_scheduled_at=? WHERE id=? AND (last_scheduled_at IS NULL OR last_scheduled_at<?)',
                    (minute_epoch, wf['id'], minute_epoch),
                ).rowcount
            if not claimed:
                continue
            token = f"cron:{wf['id']}:{minute_epoch}"
            try:
                run_id = workflow_engine.start(wf['id'], token, {'text': f'Scheduled trigger ({now.isoformat(timespec="minutes")})',
                                                                 'scheduledAt': minute_epoch},
                                               trigger_type='schedule')
                launched.append(run_id)
            except Exception:
                logger.exception('Scheduled launch failed for workflow %s', wf['id'])
        return launched


workflow_scheduler = WorkflowScheduler()


def verify_webhook_token(workflow_id: str, supplied_token: str | None) -> None:
    with db_read() as db:
        row = db.execute('SELECT webhook_token FROM workflows WHERE id=?', (workflow_id,)).fetchone()
    if row is None:
        raise LookupError('Workflow not found')
    expected = row['webhook_token']
    if not expected or not supplied_token or not hmac.compare_digest(expected, supplied_token):
        raise PermissionError('Invalid or disabled webhook token')


def webhook_idempotency_key(workflow_id: str, raw_key: str | None) -> str:
    cleaned = (raw_key or '').strip()
    if not cleaned:
        return f'wh:{workflow_id}:{uuid4().hex}'
    digest = hashlib.sha256(f'{workflow_id}:{cleaned}'.encode('utf-8')).hexdigest()
    return f'wh:{workflow_id[:48]}:{digest}'


def trigger_webhook(workflow_id: str, supplied_token: str | None, payload: dict[str, Any],
                    idempotency_key: str | None = None, *, token_verified: bool = False) -> str:
    if not token_verified:
        verify_webhook_token(workflow_id, supplied_token)
    data = payload if isinstance(payload, dict) else {'value': payload}
    input_data = data if 'text' in data else {**data, 'text': str(data.get('message') or data.get('prompt') or '')}
    req_id = webhook_idempotency_key(workflow_id, idempotency_key)
    return workflow_engine.start(workflow_id, req_id, input_data, trigger_type='webhook')


def parse_workflow_command(content: str, *, bound_workflow_id: str | None = None) -> dict[str, str] | None:
    match = _WORKFLOW_CMD_RE.match((content or '').strip())
    if not match:
        return None
    rest = (match.group(1) or '').strip()
    if not rest:
        return {'target': '', 'inputText': ''}
    if rest[0] in ('"', "'"):
        quote = rest[0]
        end = rest.find(quote, 1)
        if end != -1:
            target = rest[1:end].strip()
            input_text = rest[end + 1:].strip()
            if input_text.startswith('-- '):
                return {'target': target, 'inputText': input_text[3:].strip()}
            if not bound_workflow_id:
                return {'target': target, 'inputText': input_text}
            for workflow in repo.list_workflows():
                if target.lower() in (workflow['id'].lower(), workflow['name'].lower()):
                    return {'target': workflow['id'], 'inputText': input_text}
            return {'target': bound_workflow_id, 'inputText': rest}
    if ' -- ' in rest:
        target, input_text = rest.split(' -- ', 1)
        return {'target': target.strip(), 'inputText': input_text.strip()}
    if bound_workflow_id:
        return {'target': bound_workflow_id, 'inputText': rest}
    if '\n' in rest:
        first, remainder = rest.split('\n', 1)
        return {'target': first.strip(), 'inputText': remainder.strip()}
    # Match longest workflow name or id prefix if multiple words are given without quotes
    workflows = repo.list_workflows()
    lowered = rest.lower()
    candidates = sorted(
        (value for workflow in workflows for value in (workflow['id'], workflow['name'])),
        key=len, reverse=True,
    )
    for candidate in candidates:
        tail = rest[len(candidate):]
        if lowered.startswith(candidate.lower()) and (not tail or tail[0].isspace()):
            return {'target': candidate, 'inputText': tail.strip()}
    parts = rest.split(None, 1)
    return {'target': parts[0].strip(), 'inputText': (parts[1] if len(parts) > 1 else '').strip()}


def _save_system_notice(conversation_id: str, text: str, *, after_created_at: int | None = None,
                        run_id: str | None = None) -> dict[str, Any]:
    now = max(int(time.time() * 1000), (after_created_at or 0) + 1)
    msg = {
        'id': new_message_id(),
        'conversationId': conversation_id,
        'role': 'system',
        'agentId': None,
        'parts': [{'type': 'text', 'content': text}],
        'status': 'complete',
        'parentMessageId': None,
        'mentionedAgentIds': [],
        'runId': run_id,
        'usage': None,
        'createdAt': now,
    }
    with db_tx() as conn:
        conn.execute(
            '''INSERT INTO messages (id, conversation_id, role, agent_id, parts, status,
               parent_message_id, mentioned_agent_ids, run_id, usage, created_at)
               VALUES (?, ?, 'system', NULL, ?, 'complete', NULL, '[]', ?, NULL, ?)''',
            (msg['id'], conversation_id, repo._json(msg['parts']), run_id, now),
        )
        conn.execute('UPDATE conversations SET updated_at = ? WHERE id = ?', (now, conversation_id))
    event_bus.publish({'type': 'message.added', 'conversationId': conversation_id, 'timestamp': now, 'message': msg})
    return msg


def handle_workflow_command(*, conversation_id: str, target: str, input_text: str,
                            input_data: dict[str, Any] | None = None, trigger_message_id: str | None = None,
                            trigger_message: dict[str, Any] | None = None,
                            after_created_at: int | None = None,
                            bot_member: dict[str, Any] | None = None) -> dict[str, Any]:
    if trigger_message is not None:
        trigger_message_id = trigger_message['id']
    if trigger_message_id:
        try:
            chosen = repo.get_workflow(target)
        except LookupError as exc:
            raise ValueError('绑定的工作流已不存在') from exc
    else:
        workflows = repo.list_workflows()
        if not workflows:
            msg = _save_system_notice(conversation_id, '当前没有可用的工作流，请先在编排画布中创建。',
                                      after_created_at=after_created_at)
            return {'kind': 'empty', 'message': msg, 'runId': None}
        chosen = None
        if not target:
            with db_read() as db:
                row = db.execute('SELECT workflow_id FROM conversations WHERE id=?', (conversation_id,)).fetchone()
            bound_id = row[0] if row else None
            if bound_id:
                chosen = next((wf for wf in workflows if wf['id'] == bound_id), None)
            if not chosen:
                listing = '\n'.join(f"- `{wf['name']}` (`{wf['id']}`)" for wf in workflows)
                msg = _save_system_notice(
                    conversation_id,
                    f'请指定要运行的工作流：`/workflow <名称或ID> [输入]`\n\n可用工作流：\n{listing}',
                    after_created_at=after_created_at,
                )
                return {'kind': 'list', 'message': msg, 'runId': None}
        else:
            needle = target.lower()
            chosen = (
                next((wf for wf in workflows if wf['id'].lower() == needle or wf['name'].lower() == needle), None)
                or next((wf for wf in workflows if needle in wf['name'].lower() or needle in wf['id'].lower()), None)
            )
            if not chosen:
                listing = ', '.join(f"`{wf['name']}`" for wf in workflows)
                msg = _save_system_notice(conversation_id, f'未找到工作流「{target}」。可用工作流：{listing}',
                                          after_created_at=after_created_at)
                return {'kind': 'not_found', 'message': msg, 'runId': None}

    try:
        token = f'msg:{trigger_message_id}' if trigger_message_id else f'cmd:{uuid4().hex}'
        payload = {'text': input_text, **(input_data or {})}
        run_id = workflow_engine.start(chosen['id'], token, payload,
                                       conversation_id=conversation_id, trigger_type='message',
                                       trigger_message=trigger_message, bot_member=bot_member)
    except Exception as exc:
        if trigger_message is not None:
            if isinstance(exc, RuntimeError):
                raise
            raise ValueError(f"启动工作流「{chosen['name']}」失败：{exc}") from exc
        msg = _save_system_notice(conversation_id, f"启动工作流「{chosen['name']}」失败：{exc}",
                                  after_created_at=after_created_at)
        return {'kind': 'error', 'message': msg, 'runId': None}

    msg = _save_system_notice(
        conversation_id,
        f"已启动工作流「{chosen['name']}」（运行 ID：`{run_id}`）" + (f"\n输入：{input_text}" if input_text else ''),
        after_created_at=after_created_at,
        run_id=run_id,
    )
    return {'kind': 'started', 'workflowId': chosen['id'], 'runId': run_id, 'message': msg}
