from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.db.client import close_db, init_db
from app.observability import flush_traces
from app.runner.agent_runner import agent_runner
from app.runner.delegated_question_reactor import DelegatedQuestionReactor
from app.services.background_task_service import background_task_service
from app.workflow.workflow_engine import workflow_engine
from app.workflow.triggers import workflow_scheduler
from app.routers import (
    agents,
    background_tasks,
    artifacts,
    attachments,
    bots,
    conversations,
    deployments,
    fs,
    messages,
    misc,
    mobile,
    pending,
    providers,
    provider_threads,
    runtime,
    skills,
    ws,
    workflows,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _app.state.ws_shutdown = asyncio.Event()
    _app.state.ws_connections = set()
    init_db()
    background_task_service.recover()
    questions = DelegatedQuestionReactor()
    questions.start()
    agent_runner.recover()
    workflow_engine.recover()
    workflow_scheduler.start()
    try:
        yield
    finally:
        await workflow_scheduler.shutdown()
        await ws.shutdown(_app)
        await workflow_engine.shutdown()
        await background_task_service.shutdown()
        await questions.stop()
        await agent_runner.shutdown()
        from app.services.external_sessions import external_sessions
        await external_sessions.close()
        for instance_id in providers.auth_flows.keys() | providers.acp_auth_flows.keys():
            await providers.auth_cleanup(instance_id)
        close_db()
        await asyncio.to_thread(flush_traces)


app = FastAPI(title="AgentHub FastAPI Backend", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(ws.router)
app.include_router(workflows.router)
app.include_router(agents.router)
app.include_router(bots.router)
app.include_router(conversations.router)
app.include_router(messages.router)
app.include_router(artifacts.router)
app.include_router(attachments.router)
app.include_router(fs.router)
app.include_router(pending.router)
app.include_router(providers.router)
app.include_router(provider_threads.router)
app.include_router(runtime.router)
app.include_router(skills.router)
app.include_router(background_tasks.router)
app.include_router(deployments.router)
app.include_router(misc.router)
app.include_router(mobile.router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
