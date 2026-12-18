import json
from contextlib import contextmanager
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Request, WebSocket
from pydantic import BaseModel, Field, field_validator

from app.db.client import db_read
from app.services.settings_service import InvalidDefaultWorkflow, update_app_settings
from app.workflow import repository as repo, triggers, ws_hub
from app.workflow.workflow_engine import workflow_engine
from app.runner.run_queue import publish

router = APIRouter(prefix='/api', tags=['workflows'])


@contextmanager
def workflow_errors():
    try:
        yield
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(401, str(exc)) from exc
    except repo.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc


class Binding(BaseModel):
    workflowId: str | None


class RunControl(BaseModel):
    action: Literal['cancel']


@router.post('/workflows/runs/{run_id}/control', status_code=202)
async def control_run(run_id: str, body: RunControl) -> dict:
    with workflow_errors():
        run = repo.read_run(run_id)
        workflow_engine.control(run['workflow_id'], run_id, body.action, None, None)
        return {'runId': run_id, 'action': body.action}


@router.get('/workflows')
async def workflows() -> dict:
    return {'workflows': repo.list_workflows()}


@router.get('/workflows/active-runs')
async def active_runs() -> dict:
    with db_read() as db:
        rows = db.execute('''SELECT * FROM workflow_runs WHERE conversation_id IS NOT NULL AND status IN
            ('queued','running','waiting_approval','paused')''').fetchall()
    return {'runs': [ws_hub.run_view(row) for row in rows]}


@router.post('/workflows', status_code=201)
async def create_workflow(definition: repo.Definition) -> dict:
    with workflow_errors():
        return {'workflow': repo.save_new(definition)}


@router.put('/workflows/{workflow_id}/default')
async def set_default(workflow_id: str) -> dict:
    try:
        settings = update_app_settings({'defaultWorkflowId': workflow_id})
    except InvalidDefaultWorkflow as exc:
        raise HTTPException(404, str(exc)) from exc
    return {'defaultWorkflowId': settings['defaultWorkflowId']}


@router.delete('/workflows/default')
async def clear_default() -> dict:
    settings = update_app_settings({'defaultWorkflowId': None})
    return {'defaultWorkflowId': settings['defaultWorkflowId']}


class Duplicate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    bindConversationId: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator('name', mode='before')
    @classmethod
    def strip_name(cls, value):
        return value.strip() if isinstance(value, str) else value


@router.post('/workflows/{workflow_id}/duplicate', status_code=201)
async def duplicate(workflow_id: str, body: Duplicate | None = None) -> dict:
    body = body or Duplicate()
    with workflow_errors():
        workflow = repo.duplicate_workflow(workflow_id, body.name, body.bindConversationId)
        if body.bindConversationId:
            publish(body.bindConversationId, 'conversation.updated', workflowId=workflow['id'])
        return {'workflow': workflow}


@router.delete('/workflows/{workflow_id}', status_code=204)
async def delete_workflow(workflow_id: str) -> None:
    with workflow_errors():
        repo.delete_workflow(workflow_id)


@router.get('/workflows/{workflow_id}/snapshot')
async def workflow_snapshot(workflow_id: str, runId: str | None = None) -> dict:
    with workflow_errors():
        return ws_hub.snapshot(workflow_id, runId)


@router.put('/conversations/{conversation_id}/workflow')
async def bind_workflow(conversation_id: str, binding: Binding) -> dict:
    with workflow_errors():
        conversation = repo.bind_workflow(conversation_id, binding.workflowId)
        publish(conversation_id, 'conversation.updated', workflowId=binding.workflowId)
        return {'conversation': conversation}


@router.post('/workflows/{workflow_id}/runs', status_code=201)
async def launch_workflow(workflow_id: str, launch: ws_hub.Launch) -> dict:
    with workflow_errors():
        run_id = workflow_engine.start(workflow_id, launch.idempotencyKey, launch.input,
                                       conversation_id=launch.conversationId, workspace_path=launch.workspacePath)
        return {'runId': run_id}


class WebhookRotate(BaseModel):
    rotate: bool = False


@router.post('/workflows/{workflow_id}/webhook-token')
async def issue_webhook_token(workflow_id: str, body: WebhookRotate | None = None) -> dict:
    with workflow_errors():
        token = repo.ensure_webhook_token(workflow_id, rotate=bool(body and body.rotate))
        return {'webhookToken': token}


@router.delete('/workflows/{workflow_id}/webhook-token', status_code=204)
async def delete_webhook_token(workflow_id: str) -> None:
    with workflow_errors():
        repo.revoke_webhook_token(workflow_id)


WEBHOOK_MAX_BODY_BYTES = 1024 * 1024  # 1 MiB cap


async def _read_bounded_body(request: Request, limit: int = WEBHOOK_MAX_BODY_BYTES) -> bytes:
    content_length = request.headers.get('content-length')
    if content_length:
        try:
            if int(content_length) > limit:
                raise HTTPException(413, f'Webhook payload exceeds {limit} bytes')
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise HTTPException(413, f'Webhook payload exceeds {limit} bytes')
        chunks.append(chunk)
    return b''.join(chunks)


@router.post('/workflows/{workflow_id}/webhook', status_code=201)
async def invoke_workflow_webhook(
    workflow_id: str,
    request: Request,
    token: str | None = None,
    x_webhook_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
    x_idempotency_key: str | None = Header(default=None),
) -> dict:
    bearer = authorization[7:].strip() if authorization and authorization.lower().startswith('bearer ') else None
    supplied = x_webhook_token or bearer or token
    with workflow_errors():
        # Authenticate BEFORE reading or buffering the request body
        triggers.verify_webhook_token(workflow_id, supplied)
    raw = await _read_bounded_body(request)
    payload: dict = {}
    if raw:
        try:
            parsed = json.loads(raw.decode('utf-8'))
            payload = parsed if isinstance(parsed, dict) else {'value': parsed}
        except Exception:
            payload = {'text': raw.decode('utf-8', errors='replace')}
    with workflow_errors():
        run_id = triggers.trigger_webhook(workflow_id, supplied, payload,
                                          idempotency_key=x_idempotency_key, token_verified=True)
        return {'runId': run_id}


@router.websocket('/ws/workflows/{workflow_id}')
async def workflow_socket(socket: WebSocket, workflow_id: str) -> None:
    await ws_hub.connect(socket, workflow_id)
