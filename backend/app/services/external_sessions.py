import asyncio
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
import json
from pathlib import Path
from uuid import uuid4
from weakref import WeakValueDictionary

from app.adapters.external.drivers import CodexAppServerClient, DRIVERS
from app.adapters.external.acp import ACP_KINDS
from app.adapters.external.rpc import StdioClient
from app.adapters.external.history import HandoffBudgetError, is_command, prepare_history
from app.adapters.types import AdapterInput
from app.db.client import db_read, db_tx
from app.runner.run_queue import now_ms
from app.runner.run_queue import persist_queued_message, publish, publish_queue
from app.adapters.multimodal import load_attachments
from app.services.provider_instances import (
    CLAUDE_PROVIDER_KEYS,
    NewInstance, continuation_key, inherited_account_identity, provider_instances, runtime_env, unpack, validate_instance,
)
from app.services.settings_service import get_effective_api_key
from app.services.workspace_utils import is_path_safe
from app.tools.command_scope import command_scopes


@dataclass
class ExternalSession:
    instance_id: str
    instance: NewInstance
    identity: str
    native_thread: str | None
    client: StdioClient
    history_state: dict = field(default_factory=dict)
    inline_history: dict | None = None
    save_history: Callable[[dict], None] | None = None
    replaced_thread: str | None = None


class ExternalSessionManager:
    def __init__(self) -> None:
        self.idle = {}
        self.timers = {}
        self.active = {}
        self.usage = {}
        self.locks = WeakValueDictionary()

    def record_usage(self, instance_id: str, limits: object) -> None:
        if limits is None:
            return
        if isinstance(limits, dict) and isinstance(limits.get("rateLimitType"), str):
            existing = self.usage.get(instance_id)
            by_type = dict(existing.get("rateLimitsByType")) if isinstance(existing, dict) and isinstance(existing.get("rateLimitsByType"), dict) else {}
            by_type[limits["rateLimitType"]] = limits
            self.usage[instance_id] = {**limits, "rateLimitsByType": by_type, "checkedAt": now_ms()}
            return
        if isinstance(limits, dict) and "checkedAt" not in limits:
            self.usage[instance_id] = {**limits, "checkedAt": now_ms()}
            return
        self.usage[instance_id] = limits

    def config(self, agent: dict) -> tuple[str, NewInstance]:
        kind = agent["adapterName"]
        instance_id = agent.get("providerInstanceId")
        if not instance_id and kind in ("external", "acp-registry"):
            raise ValueError("Bind this agent to a provider instance first")
        if instance_id is None and kind in DRIVERS and kind != "acp-registry":
            instance_id = "pi_default_" + kind
            with db_tx() as db:
                db.execute("""INSERT OR IGNORE INTO provider_instances
                           (id,driver_kind,display_name,created_at,updated_at) VALUES(?,?,?,?,?)""",
                           (instance_id, kind, kind, now_ms(), now_ms()))
        instance = unpack(provider_instances.row(instance_id))
        if not instance.enabled or kind not in ("external", instance.driverKind):
            raise ValueError("Disabled or incompatible provider instance")
        instance.apiKey = agent.get("apiKey") or instance.apiKey
        if not instance.apiKey and instance.driverKind in ("codex", "claude-code-cli", "deepseek-harness"):
            key_provider = {"codex": "openai", "claude-code-cli": "anthropic", "deepseek-harness": "deepseek"}[instance.driverKind]
            instance.apiKey = get_effective_api_key(key_provider)
        if agent.get("apiBaseUrl"):
            instance.config.apiBaseUrl = agent["apiBaseUrl"]
        validate_instance(instance)
        return instance_id, instance

    @asynccontextmanager
    async def lease(self, agent: dict, inp: AdapterInput, abort: asyncio.Event) -> AsyncIterator[ExternalSession]:
        key = (inp.conversation_id, inp.agent_id, inp.session_scope_key)
        lock = self.locks.setdefault(key, asyncio.Lock())
        async with lock:
            async with self._open(agent, inp, abort) as session:
                yield session

    @asynccontextmanager
    async def _open(self, agent: dict, inp: AdapterInput, abort: asyncio.Event) -> AsyncIterator[ExternalSession]:
        instance_id, instance = self.config(agent)
        cwd = str(Path(inp.workspace_path).resolve(strict=True))
        if not is_path_safe(cwd):
            raise ValueError("Unsafe provider workspace")
        options = {"options": inp.provider_options, "model": inp.model_id,
                   "account": inherited_account_identity(instance)}
        if inp.bot_context:
            options["bot"] = inp.bot_context
        env = None
        if instance.driverKind == "claude-code-cli":
            # Hash the same settings snapshot used to launch the bridge, even on cache hits.
            env = runtime_env(instance_id, instance)
            options["claude"] = {k: env[k] for k in CLAUDE_PROVIDER_KEYS if k in env}
        identity = continuation_key(instance, cwd, options)
        key = (inp.conversation_id, inp.agent_id, instance_id, identity, inp.session_scope_key)
        with db_read() as db:
            row = db.execute("""SELECT native_thread_id, runtime_options_json
                FROM provider_sessions WHERE conversation_id=? AND agent_id=?
                AND provider_instance_id=? AND continuation_key=? AND session_scope_key=? AND status='active'""", key).fetchone()
        client = self.idle.pop(key, None)
        timer = self.timers.pop(key, None)
        if timer:
            timer.cancel()
        if client and client.reader.done():
            await client.close()
            client = None
        if client and not row:
            await client.close()
            client = None
        scope = command_scopes.get(inp.run_id)
        scope.check()
        if client is None:
            if env is None:
                env = runtime_env(instance_id, instance)
            if instance.driverKind == "pi":
                mcp_srv = getattr(inp, "mcp_server", None)
                client = await DRIVERS["pi"].open(
                    instance, cwd, env,
                    mcp_url=getattr(inp, "mcp_url", None),
                    mcp_token=mcp_srv.token if mcp_srv else None,
                    approval_mode=getattr(inp, "approval_mode", "ask"),
                )
            else:
                client = await DRIVERS[instance.driverKind].open(instance, cwd, env)
        client.runtime_secrets = tuple(value for value in instance.env.values() if value)
        self.active[inp.run_id] = client
        scope.external_processes.add(client)
        try:
            saved = json.loads(row[1]) if row else {}
            state = saved.get("_handoff", {"cursor": saved.get("_lastPeerId")})
            session = ExternalSession(instance_id, instance, identity, row[0] if row else None, client, state)
            if (inp.session_scope_key == "conversation" or inp.session_scope_key.startswith("bot:")) and not inp.run_id.startswith("control_"):
                session.save_history = lambda data: self._save_history(inp, session, data)
                if session.native_thread:
                    window = min(state.get("window", 128000), state.get("threshold", float("inf")))
                    replace = state.get("status") == "pending" or (
                        not is_command(inp.prompt) and state.get("used", 0) >= window * 0.90)
                    if not replace and not is_command(inp.prompt):
                        try:
                            prepare_history(inp, True, state)
                        except HandoffBudgetError:
                            replace = True
                    if replace:
                        try:
                            prepare_history(inp, False, state)
                        except HandoffBudgetError:
                            # Align with history_prompt(): allow thread rebuild and omit history cleanly when budget is tight.
                            pass
                        session.replaced_thread, session.native_thread = session.native_thread, None
            yield session
            reusable = not (instance.driverKind in (*ACP_KINDS, "opencode", "pi") or abort.is_set() or scope.cancelled.is_set()
                            or client.reader.done() or client.requests)
            if reusable and isinstance(client, CodexAppServerClient) and session.native_thread:
                reusable = await client.unload_thread(session.native_thread)
            if not reusable:
                await client.close()
            else:
                client.handler = None
                previous = self.idle.pop(key, None)
                if previous:
                    await previous.close()
                self.idle[key] = client
                self.timers[key] = asyncio.get_running_loop().call_later(120, self.evict, key)
        except BaseException:
            await client.close()
            raise
        finally:
            scope.external_processes.discard(client)
            self.active.pop(inp.run_id, None)

    def evict(self, key: tuple[str, str, str, str, str]) -> None:
        client = self.idle.pop(key, None)
        self.timers.pop(key, None)
        if client:
            asyncio.create_task(client.close())

    async def close(self, conversation_id: str | None = None, instance_id: str | None = None) -> None:
        keys = [key for key in self.idle if (conversation_id is None or key[0] == conversation_id)
                and (instance_id is None or key[2] == instance_id)]
        for key in keys:
            timer = self.timers.pop(key, None)
            client = self.idle.pop(key, None)
            if timer:
                timer.cancel()
            if client:
                await client.close()

    def bind(self, inp: AdapterInput, session: ExternalSession, thread: str) -> None:
        if session.replaced_thread == thread:
            raise ValueError("Provider returned the previous thread during handoff recovery")
        if session.native_thread != thread:
            session.history_state = {k: v for k, v in session.history_state.items() if k in ("window", "threshold")}
        session.native_thread = thread
        options = {**inp.provider_options, "_handoff": session.history_state}
        if inp.bot_context:
            options["_botDelivery"] = inp.bot_context
        with db_tx() as db:
            db.execute("""UPDATE provider_sessions SET status='invalidated' WHERE conversation_id=?
                       AND agent_id=? AND provider_instance_id<>? AND session_scope_key=?""",
                       (inp.conversation_id, inp.agent_id, session.instance_id, inp.session_scope_key))
            db.execute("""INSERT INTO provider_sessions(id,conversation_id,agent_id,provider_instance_id,driver_kind,
                continuation_key,native_thread_id,workspace_cwd,model_id,runtime_options_json,created_at,updated_at,session_scope_key)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(conversation_id,agent_id,provider_instance_id,session_scope_key) DO UPDATE SET
                continuation_key=excluded.continuation_key,native_thread_id=excluded.native_thread_id,
                last_native_turn_id=CASE WHEN native_thread_id=excluded.native_thread_id THEN last_native_turn_id END,
                workspace_cwd=excluded.workspace_cwd,model_id=excluded.model_id,
                runtime_options_json=excluded.runtime_options_json,status='active',updated_at=excluded.updated_at""",
                       ("ps_" + uuid4().hex, inp.conversation_id, inp.agent_id, session.instance_id,
                        session.instance.driverKind, session.identity, thread, inp.workspace_path, inp.model_id,
                        json.dumps(options), now_ms(), now_ms(), inp.session_scope_key))

    def acknowledge_history(self, inp: AdapterInput) -> None:
        session = inp.external_session
        if session.save_history:
            state = session.history_state
            if session.inline_history:
                state.update(session.inline_history)
            session.save_history(state)

    def _save_history(self, inp: AdapterInput, session: ExternalSession, state: dict) -> None:
        with db_tx() as db:
            db.execute("""UPDATE provider_sessions SET runtime_options_json=json_set(runtime_options_json,'$._handoff',json(?))
                WHERE conversation_id=? AND agent_id=? AND provider_instance_id=? AND continuation_key=?
                AND session_scope_key=? AND native_thread_id=? AND status='active'""",
                (json.dumps(state), inp.conversation_id, inp.agent_id, session.instance_id, session.identity,
                 inp.session_scope_key, session.native_thread))

    def record_turn(self, inp: AdapterInput, session: ExternalSession, turn: str) -> None:
        with db_tx() as db:
            db.execute("""UPDATE provider_sessions SET last_native_turn_id=?,updated_at=? WHERE conversation_id=?
                AND agent_id=? AND provider_instance_id=? AND continuation_key=? AND session_scope_key=?""",
                (turn, now_ms(), inp.conversation_id, inp.agent_id, session.instance_id, session.identity, inp.session_scope_key))

    def next_steer(self, run_id: str):
        with db_tx() as db:
            row = db.execute("""SELECT * FROM run_message_queue WHERE run_id=? AND status='queued'
                AND mode='steer' ORDER BY position LIMIT 1""", (run_id,)).fetchone()
            if row:
                items = load_attachments(row["conversation_id"], json.loads(row["attachments_json"]))
                db.execute("UPDATE run_message_queue SET status='sending' WHERE id=?", (row["id"],))
                return row["id"], row["content"], items

    def finish_steer(self, run_id: str, item_id: str, delivered: bool) -> None:
        with db_tx() as db:
            row = db.execute("SELECT * FROM run_message_queue WHERE run_id=? AND id=? AND status='sending'",
                             (run_id, item_id)).fetchone()
            if not row:
                return
            if delivered:
                message = persist_queued_message(db, row)
            else:
                db.execute("UPDATE run_message_queue SET status='queued' WHERE id=?", (item_id,))
        if delivered:
            publish(row["conversation_id"], "message.added", message=message)
        publish_queue(row["conversation_id"], run_id)


external_sessions = ExternalSessionManager()
