import asyncio
import json
import os
import threading
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ValidationError
import httpx

from app.adapters.external.acp import ACP_KINDS
from app.adapters.external.drivers import DRIVERS, capabilities, launcher
from app.adapters.external.rpc import RpcError
from app.config import get_data_dir
from app.db.client import db_tx
from app.observability import trace_step
from app.services.external_sessions import external_sessions
from app.services.acp_registry import acp_registry
from app.services import antigravity_installation
from app.runner.run_queue import now_ms
from app.services.event_bus import event_bus
from app.services.provider_instances import (
    NewInstance, claude_models, detect_local_drivers, external_catalog, provider_instances, runtime_env, unpack,
)
from app.services.workspace_utils import is_path_safe

def local_management(request: Request):
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise HTTPException(403, "Provider settings require a local origin")
    if request.client and request.client.host not in ("127.0.0.1", "::1", "testclient"):
        raise HTTPException(403, "Provider settings require a loopback connection")
    if request.url.hostname not in ("127.0.0.1", "::1", "localhost", "testserver"):
        raise HTTPException(403, "Invalid provider management host")


router = APIRouter(prefix="/api/providers", dependencies=[Depends(local_management)])
auth_flows = {}
acp_auth_flows = {}


class RegistryInstall(BaseModel):
    agentId: str
    version: str | None = None
    distribution: Literal["binary", "npx", "uvx"] | None = None


@router.get("/antigravity/release")
async def antigravity_release():
    try:
        return {"version": (await antigravity_installation.release())["version"]}
    except (httpx.HTTPError, TimeoutError, ValueError) as exc:
        raise HTTPException(502, "Antigravity release information is unavailable") from exc


@router.post("/antigravity/prepare", status_code=201)
async def prepare_antigravity():
    try:
        return {"installation": await antigravity_installation.install()}
    except (httpx.HTTPError, TimeoutError, ValueError, OSError) as exc:
        raise HTTPException(502, "Antigravity release could not be installed") from exc


@router.get("/acp-registry/search")
async def registry_search(q: str = ""):
    try:
        query = q.strip().casefold()
        agents = await acp_registry.agents()
        return {"agents": [agent for agent in agents if query in " ".join(
            str(agent.get(key, "")) for key in ("id", "name", "description")).casefold()]}
    except (httpx.HTTPError, TimeoutError, ValueError) as exc:
        raise HTTPException(502, "ACP Registry index is unavailable") from exc


@router.post("/acp-registry/prepare", status_code=201)
async def registry_prepare(body: RegistryInstall):
    try:
        return {"installation": await acp_registry.prepare(body.agentId, body.version, body.distribution)}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (httpx.HTTPError, TimeoutError) as exc:
        raise HTTPException(502, "ACP Registry download failed") from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.delete("/acp-registry/uninstall")
async def registry_uninstall(agentId: str, version: str):
    try:
        await acp_registry.uninstall(agentId, version)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"ok": True}


def row(instance_id):
    try:
        return provider_instances.row(instance_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/drivers")
def drivers():
    return {"drivers": [{"driverKind": kind, "capabilities": capabilities(kind),
                         "configSchema": NewInstance.model_json_schema()["$defs"]["ProviderConfig"]}
                        for kind in DRIVERS]}


_DETECTED_DRIVERS_TTL_S = 30.0
_detected_drivers_lock = threading.Lock()
_detected_drivers_cache: tuple[tuple[str, str], float, list[dict]] | None = None


def _cached_detected_drivers() -> list[dict]:
    global _detected_drivers_cache
    key = (os.environ.get("PATH", ""), str(get_data_dir()))
    now = time.monotonic()
    with _detected_drivers_lock:
        if _detected_drivers_cache and _detected_drivers_cache[0] == key and now - _detected_drivers_cache[1] < _DETECTED_DRIVERS_TTL_S:
            return _detected_drivers_cache[2]
    detected = detect_local_drivers()
    with _detected_drivers_lock:
        _detected_drivers_cache = (key, time.monotonic(), detected)
    return detected


@router.get("")
@router.get("/instances")
def instances(request: Request):
    providers = provider_instances.list()
    skip_detect = request.headers.get("x-skip-driver-detect") == "1"
    return {
        "instances": providers,
        "externalCatalog": external_catalog(providers),
        "detectedDrivers": [] if skip_detect else _cached_detected_drivers(),
    }


@router.post("/{instance_id}/ensure-agent")
def ensure_agent(instance_id: str):
    try:
        agent = provider_instances.ensure_agent(instance_id)
        return {"agent": {key: value for key, value in agent.items() if key != "apiKey"}}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/instances", status_code=201)
def create(body: NewInstance):
    try:
        return {"instance": provider_instances.save(body)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.patch("/instances/{instance_id}")
async def patch(instance_id: str, body: dict):
    try:
        saved = provider_instances.update(instance_id, body)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValidationError:
        raise HTTPException(422, "Invalid provider configuration")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await auth_cleanup(instance_id)
    await external_sessions.close(instance_id=instance_id)
    external_sessions.usage.pop(instance_id, None)
    return {"instance": saved}


@router.delete("/instances/{instance_id}")
async def delete(instance_id: str):
    try:
        provider_instances.delete(instance_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    await auth_cleanup(instance_id)
    await external_sessions.close(instance_id=instance_id)
    external_sessions.usage.pop(instance_id, None)
    return {"ok": True}


class ProbeRequest(BaseModel):
    cwd: str | None = None


@router.post("/instances/{instance_id}/probe")
async def probe(instance_id: str, body: ProbeRequest | None = None):
    original = row(instance_id)
    instance = unpack(original)
    cwd = str(Path(body.cwd if body and body.cwd else get_data_dir()).resolve())
    if not is_path_safe(cwd) or not Path(cwd).is_dir():
        raise HTTPException(422, "Unsafe or missing probe directory")
    snapshot = {"instanceId": instance_id, "driverKind": instance.driverKind, "displayName": instance.displayName,
                "enabled": instance.enabled, "models": [], "checkedAt": now_ms(), "capabilities": capabilities(instance.driverKind)}
    if not instance.enabled:
        raise HTTPException(409, "Provider instance is disabled")
    driver = DRIVERS[instance.driverKind]
    probe_secrets = tuple(v for v in (instance.apiKey, *instance.env.values()) if v)
    with trace_step(
        "provider.probe",
        as_type="span",
        metadata={"instance_id": instance_id, "driver_kind": instance.driverKind, "home_mode": instance.config.homeMode},
        secrets=probe_secrets,
    ) as obs:
        try:
            env = runtime_env(instance_id, instance)
            client = await driver.open(instance, cwd, env)
            try:
                snapshot.update(await driver.probe(client, cwd, instance))
                if instance.driverKind == "claude-code-cli":
                    snapshot["models"] = claude_models(env) or snapshot["models"]
                snapshot["status"] = "ready" if snapshot["auth"]["authenticated"] else "unauthenticated"
            finally:
                await client.close()
        except FileNotFoundError:
            snapshot.update(status="not_installed", statusMessage="Install the provider runtime or configure binaryPath")
        except RpcError as exc:
            snapshot.update(status="incompatible" if exc.code == -32001 and instance.driverKind == "antigravity" else "error",
                            statusMessage=str(exc))
        except (RuntimeError, OSError, ValueError, TimeoutError) as exc:
            snapshot.update(status="error", statusMessage=f"Provider probe failed ({type(exc).__name__})")
        obs.extra_metadata.update(probe_status=snapshot["status"], model_count=len(snapshot.get("models", [])))
        if snapshot["status"] in ("error", "incompatible"):
            obs.status = "failed"
        if obs.capture_content:
            obs.output = {"status": snapshot["status"], "statusMessage": snapshot.get("statusMessage")}
    with db_tx() as db:
        if not db.execute("""UPDATE provider_instances SET last_snapshot_json=?,last_probed_at=?
                            WHERE id=? AND updated_at=?""",
                          (json.dumps(snapshot), snapshot["checkedAt"], instance_id, original["updated_at"])).rowcount:
            raise HTTPException(409, "Provider configuration changed during probe")
    event_bus.publish({"type": "provider.status.updated", "instanceId": instance_id,
                       "snapshot": snapshot, "timestamp": now_ms()})
    return {"snapshot": snapshot}


class AuthStart(BaseModel):
    method: str | None = None


async def auth_cleanup(instance_id):
    if flow := acp_auth_flows.pop(instance_id, None):
        client, work, timer = flow
        timer.cancel()
        work.cancel()
        await asyncio.gather(work, return_exceptions=True)
        await client.close()
    if entry := auth_flows.pop(instance_id, None):
        client, timer = entry
        timer.cancel()
        await client.close()


@router.post("/instances/{instance_id}/auth/start")
async def start_auth(instance_id: str, body: AuthStart | None = None):
    instance = unpack(row(instance_id))
    if not instance.enabled:
        raise HTTPException(409, "Provider instance is disabled")
    env = runtime_env(instance_id, instance)
    if instance.driverKind in ACP_KINDS:
        await auth_cleanup(instance_id)
        driver = DRIVERS[instance.driverKind]
        if instance.driverKind == "antigravity" and body and body.method == "cli_login":
            command, _ = driver.runtime_command(instance, env)
            profile_keys = ("HOME", "USERPROFILE", "GEMINI_HOME", "SSH_CONNECTION",
                            "AGY_ACP_FORCE_FILE_STORAGE", "AGY_CLI_DISABLE_AUTO_UPDATE")
            return {"method": "cli_login", "argv": [*command, "--login"],
                    "environment": {key: env[key] for key in profile_keys}}
        try:
            client = await driver.open(instance, str(get_data_dir()), env)
        except (OSError, RpcError, TimeoutError, ValueError) as exc:
            raise HTTPException(503, "ACP authentication runtime is unavailable") from exc
        methods = client.info.get("authMethods", [])
        method = body.method if body else None
        if not method and methods:
            method = methods[0]["id"]
        advertised = next((item for item in methods if item.get("id") == method), None)
        if not method or advertised is None:
            await client.close()
            raise HTTPException(422, "Select an authentication method advertised by the ACP agent")
        if advertised.get("type") == "terminal":
            await client.close()
            command, _ = driver.command(instance)
            args = advertised.get("args") or []
            if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
                raise HTTPException(422, "Invalid ACP login arguments")
            return {"method": "cli_login", "argv": [command[0], *args],
                    "environment": {key: env[key] for key in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME") if key in env}}
        work = asyncio.create_task(client.authenticate(method))
        timer = asyncio.get_running_loop().call_later(300, lambda: asyncio.create_task(auth_cleanup(instance_id)))
        acp_auth_flows[instance_id] = (client, work, timer)
        return {"status": "pending", "method": method}
    if instance.driverKind in ("opencode", "pi", "cursor", "muse"):
        cli_map = {
            "opencode": (instance.config.binaryPath or "opencode", ["auth", "login"], ("XDG_CONFIG_HOME", "HOME", "USERPROFILE")),
            "pi": (instance.config.binaryPath or "pi", ["login"], ("PI_CODING_AGENT_DIR", "HOME", "USERPROFILE")),
            "cursor": (instance.config.binaryPath or "cursor-agent", ["login"], ("CURSOR_CONFIG_DIR", "HOME", "USERPROFILE")),
            "muse": (instance.config.binaryPath or "muse", ["login"], ("MUSE_HOME", "HOME", "USERPROFILE")),
        }
        binary, args, env_keys = cli_map[instance.driverKind]
        return {"method": "cli_login", "argv": [binary, *args],
                "environment": {key: env[key] for key in env_keys if key in env}}
    if body and body.method not in (None, "chatgpt", "chatgptDeviceCode", "cli_login"):
        raise HTTPException(422, "Invalid provider authentication method")
    if instance.driverKind == "claude-code-cli" or (body and body.method == "cli_login"):
        claude = instance.driverKind == "claude-code-cli"
        home_var = "CLAUDE_CONFIG_DIR" if claude else "CODEX_HOME"
        return {"method": "cli_login", "environment": {home_var: env[home_var]},
                "argv": [instance.config.binaryPath or ("claude" if claude else "codex"),
                         *(["auth", "login"] if claude else ["login"])]}
    await auth_cleanup(instance_id)
    try:
        client = await DRIVERS["codex"].open(instance, str(get_data_dir()), env)
    except (OSError, RpcError, TimeoutError, ValueError) as exc:
        raise HTTPException(503, "Codex authentication runtime is unavailable") from exc
    try:
        started = await client.call("account/login/start", {"type": body.method if body and body.method else "chatgpt"})
        timer = asyncio.get_running_loop().call_later(600, lambda: asyncio.create_task(auth_cleanup(instance_id)))
        auth_flows[instance_id] = (client, timer)
        return started
    except BaseException:
        await client.close()
        raise


@router.post("/instances/{instance_id}/auth/complete")
async def complete_auth(instance_id: str):
    if flow := acp_auth_flows.get(instance_id):
        _, work, _ = flow
        if not work.done():
            return {"status": "pending"}
        try:
            work.result()
        except (RpcError, ValueError, TimeoutError) as exc:
            raise HTTPException(401, str(exc)) from exc
        finally:
            await auth_cleanup(instance_id)
    result = await probe(instance_id)
    if result["snapshot"]["status"] == "ready":
        await auth_cleanup(instance_id)
    return result


@router.get("/instances/{instance_id}/usage")
async def usage(instance_id: str):
    instance = unpack(row(instance_id))
    if not instance.enabled:
        raise HTTPException(409, "Provider instance is disabled")
    if instance.driverKind == "antigravity":
        try:
            command, _ = DRIVERS["antigravity"].command(instance)
            limits = await antigravity_installation.usage(launcher(command[0]), str(get_data_dir()),
                                                           runtime_env(instance_id, instance))
            return {"limits": limits}
        except (OSError, RpcError, TimeoutError, ValueError, KeyError) as exc:
            raise HTTPException(503, "Antigravity account usage is unavailable") from exc
    if instance.driverKind == "opencode":
        try:
            client = await DRIVERS["opencode"].open(instance, str(get_data_dir()), runtime_env(instance_id, instance))
            try:
                return {"limits": await client.usage_limits(str(get_data_dir())) or external_sessions.usage.get(instance_id)}
            finally:
                await client.close()
        except (OSError, RpcError, TimeoutError, ValueError) as exc:
            raise HTTPException(503, "OpenCode account usage is unavailable") from exc
    if instance.driverKind in ("claude-code-cli", "pi", "cursor", "muse") or instance.driverKind in ACP_KINDS:
        return {"limits": external_sessions.usage.get(instance_id)}
    try:
        client = await DRIVERS["codex"].open(instance, str(get_data_dir()), runtime_env(instance_id, instance))
        try:
            limits = await client.call("account/rateLimits/read")
            external_sessions.record_usage(instance_id, limits)
            return {"limits": limits}
        finally:
            await client.close()
    except (OSError, RpcError, TimeoutError, ValueError) as exc:
        cached = external_sessions.usage.get(instance_id)
        if cached is not None:
            return {"limits": cached}
        raise HTTPException(503, "Codex account usage is unavailable") from exc
