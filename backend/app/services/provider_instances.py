from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Literal, get_args
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.config import get_data_dir
from app.db.client import db_read, db_tx, row_to_agent
from app.runner.run_queue import now_ms
from app.services.acp_registry import SEGMENT
from app.services.agent_service import create_custom_agent, list_agents_ordered
from app.services.env_policy import build_sandbox_env

DriverKind = Literal[
    "codex", "claude-code-cli", "antigravity", "fx", "kiro", "deepseek-harness", "acp-registry",
    "opencode", "pi", "cursor", "muse", "workbuddy",
]


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    binaryPath: str | None = None
    launchArgs: list[str] = Field(default_factory=list)
    homeMode: Literal["isolated", "inherit_user"] = "inherit_user"
    homePath: str | None = None
    apiBaseUrl: str | None = None
    acpAgentId: str | None = None
    acpVersion: str | None = None
    acpCommand: str | None = None


class InstanceFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    displayName: str = Field(min_length=1)
    accentColor: str | None = None
    enabled: bool = True
    config: ProviderConfig = Field(default_factory=ProviderConfig)
    env: dict[str, str] = Field(default_factory=dict)
    apiKey: str | None = None


class NewInstance(InstanceFields):
    driverKind: DriverKind


def validate_instance(instance: NewInstance) -> None:
    build_sandbox_env({}, instance.env)
    for label, value in (("acpAgentId", instance.config.acpAgentId), ("acpVersion", instance.config.acpVersion)):
        if value is not None and not SEGMENT.fullmatch(value):
            raise ValueError(f"Invalid {label}")
    if url := instance.config.apiBaseUrl:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Invalid provider API base URL")
        if instance.driverKind == "codex" and (parsed.hostname == "api.deepseek.com" or "chat/completions" in parsed.path):
            raise ValueError("Codex requires a Responses endpoint. Use the custom adapter for Chat Completions.")


def unpack(row: sqlite3.Row) -> NewInstance:
    return NewInstance(driverKind=row["driver_kind"], displayName=row["display_name"],
                       accentColor=row["accent_color"], enabled=bool(row["enabled"]),
                       config=json.loads(row["config_json"]), env=json.loads(row["env_json"]), apiKey=row["api_key"])


def public_instance(row: sqlite3.Row) -> dict:
    model = unpack(row)
    return {"id": row["id"], **model.model_dump(exclude={"apiKey", "env"}),
            "hasApiKey": bool(model.apiKey), "envNames": sorted(model.env),
            "lastSnapshot": json.loads(row["last_snapshot_json"] or "null"),
            "lastProbedAt": row["last_probed_at"], "updatedAt": row["updated_at"], "createdAt": row["created_at"]}


EXTERNAL_DRIVER_KINDS = get_args(DriverKind)
NON_EXTERNAL_ADAPTERS = {"custom", "mock", "claude-code"}

LOCAL_CLI_SPECS: tuple[tuple[DriverKind, str, str], ...] = (
    ("codex", "codex", "Codex"),
    ("claude-code-cli", "claude", "Claude Code"),
    ("workbuddy", "codebuddy", "WorkBuddy"),
    ("opencode", "opencode", "OpenCode"),
    ("cursor", "cursor-agent", "Cursor"),
    ("pi", "pi", "Pi"),
    ("muse", "muse", "Muse"),
    ("antigravity", "agy", "Antigravity"),
    ("fx", "fx", "Fx"),
    ("kiro", "kiro-cli", "Kiro"),
    ("deepseek-harness", "dsh", "DeepSeek Harness"),
)


def find_local_binary(driver_kind: str, binary: str) -> str | None:
    if found := shutil.which(binary):
        return found
    if driver_kind == "workbuddy":
        bin_dir = get_data_dir() / "tools" / "workbuddy" / "node_modules" / ".bin"
        return shutil.which(str(bin_dir / "codebuddy"))
    if driver_kind == "deepseek-harness":
        candidates: list[Path] = []
        if os.name == "nt":
            local_app_data = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
            candidates.append(local_app_data / "Programs" / "DeepSeek Harness" / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd")
            if program_files := os.environ.get("ProgramFiles"):
                candidates.append(Path(program_files) / "DeepSeek Harness" / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd")
        else:
            candidates.extend([
                Path("/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"),
                Path.home() / "Applications" / "DeepSeek Harness.app" / "Contents" / "Resources" / "runtime" / "cli" / "bin" / "dsh",
            ])
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    return None


def detect_local_drivers() -> list[dict]:
    detected = []
    for driver_kind, binary, display_name in LOCAL_CLI_SPECS:
        found = find_local_binary(driver_kind, binary)
        if found:
            detected.append({
                "driverKind": driver_kind,
                "displayName": display_name,
                "binaryPath": found,
            })
    return detected


def _is_external_agent(agent: dict) -> bool:
    adapter = agent["adapterName"]
    return (not agent["isBuiltin"] and adapter not in NON_EXTERNAL_ADAPTERS
            and (agent["providerInstanceId"] is not None or adapter in EXTERNAL_DRIVER_KINDS))


def external_catalog(instances: list[dict], agents: list[dict] | None = None) -> list[dict]:
    eligible = [agent for agent in (list_agents_ordered() if agents is None else agents) if _is_external_agent(agent)]
    entries = []
    for instance in instances:
        if not instance["enabled"]:
            continue
        bound = [agent for agent in eligible if agent["providerInstanceId"] == instance["id"]]
        for agent in bound or [None]:
            entries.append({
                "agentId": agent["id"] if agent else None,
                "providerInstanceId": instance["id"],
                "driverKind": instance["driverKind"],
                "name": agent["name"] if agent else instance["displayName"],
                "displayName": instance["displayName"],
                "accentColor": instance["accentColor"],
                "acpAgentId": instance["config"].get("acpAgentId"),
                "avatar": agent["avatar"] if agent else None,
                "modelId": agent["modelId"] if agent else None,
                "providerOptions": agent["providerOptions"] if agent else {},
                "snapshot": instance["lastSnapshot"],
            })
    for agent in eligible:
        if agent["providerInstanceId"] is None:
            entries.append({
                "agentId": agent["id"], "providerInstanceId": None, "driverKind": agent["adapterName"],
                "name": agent["name"], "displayName": agent["name"], "accentColor": None, "acpAgentId": None,
                "avatar": agent["avatar"], "modelId": agent["modelId"], "providerOptions": agent["providerOptions"],
                "snapshot": None,
            })
    return entries


class ProviderInstanceManager:
    def list(self) -> list[dict]:
        with db_read() as db:
            return [public_instance(row) for row in db.execute("SELECT * FROM provider_instances ORDER BY created_at,id")]

    @staticmethod
    def _read_row(db: sqlite3.Connection, instance_id: str) -> sqlite3.Row:
        row = db.execute("SELECT * FROM provider_instances WHERE id=?", (instance_id,)).fetchone()
        if row is None:
            raise LookupError("Provider instance not found")
        return row

    def row(self, instance_id: str) -> sqlite3.Row:
        with db_read() as db:
            return self._read_row(db, instance_id)

    def ensure_agent(self, instance_id: str) -> dict:
        with db_tx() as db:
            db.execute("BEGIN IMMEDIATE")
            instance = self._read_row(db, instance_id)
            if not instance["enabled"]:
                raise ValueError("Provider instance is disabled")
            for row in db.execute(
                "SELECT * FROM agents WHERE provider_instance_id=? ORDER BY created_at,id", (instance_id,),
            ):
                agent = row_to_agent(row)
                if _is_external_agent(agent):
                    return agent
            name = instance["display_name"]
            return create_custom_agent({
                "name": name, "description": name, "systemPrompt": "", "adapterName": "external",
                "providerInstanceId": instance_id,
            }, transaction=db)

    def save(self, instance: NewInstance) -> dict:
        validate_instance(instance)
        now = now_ms()
        instance_id = "pi_" + uuid4().hex
        with db_tx() as db:
            row = db.execute("""INSERT INTO provider_instances(display_name,accent_color,enabled,config_json,
                env_json,api_key,updated_at,driver_kind,id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?) RETURNING *""",
                (instance.displayName, instance.accentColor, instance.enabled, instance.config.model_dump_json(),
                 json.dumps(instance.env), instance.apiKey, now, instance.driverKind, instance_id, now)).fetchone()
            return public_instance(row)

    def update(self, instance_id: str, patch: dict) -> dict:
        if "driverKind" in patch:
            raise ValueError("driverKind cannot be changed")
        with db_tx() as db:
            row = db.execute("SELECT * FROM provider_instances WHERE id=?", (instance_id,)).fetchone()
            if row is None:
                raise LookupError("Provider instance not found")
            old = unpack(row)
            instance = NewInstance.model_validate({**old.model_dump(), **patch})
            validate_instance(instance)
            if continuation_key(old, "", {}) != continuation_key(instance, "", {}):
                db.execute("UPDATE provider_sessions SET status='invalidated' WHERE provider_instance_id=?", (instance_id,))
            updated = db.execute("""UPDATE provider_instances SET display_name=?,accent_color=?,enabled=?,config_json=?,
                env_json=?,api_key=?,updated_at=?,last_snapshot_json=NULL,last_probed_at=NULL WHERE id=? RETURNING *""",
                (instance.displayName, instance.accentColor, instance.enabled, instance.config.model_dump_json(),
                 json.dumps(instance.env), instance.apiKey, now_ms(), instance_id)).fetchone()
            return public_instance(updated)

    def delete(self, instance_id: str) -> None:
        with db_tx() as db:
            if not db.execute("DELETE FROM provider_instances WHERE id=?", (instance_id,)).rowcount:
                raise LookupError("Provider instance not found")


CLAUDE_MODELS = ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL",
                 "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_REASONING_MODEL")
CLAUDE_CONNECTION = ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL")
CLAUDE_PROVIDER_KEYS = (*CLAUDE_MODELS, *CLAUDE_CONNECTION)


def _claude_settings(directory: Path, instance: NewInstance) -> dict[str, str]:
    # Never pair an inherited credential with an independently configured endpoint.
    if instance.config.apiBaseUrl or any(k.upper() in CLAUDE_CONNECTION for k in instance.env):
        return {}
    try:
        settings = json.loads((directory / "settings.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError("无法读取 Claude Code settings.json，请检查本机配置") from exc
    source = settings.get("env", {}) if isinstance(settings, dict) else None
    if not isinstance(source, dict):
        raise ValueError("Claude Code settings.json 的 env 配置无效")
    values = {k: source[k].strip() for k in CLAUDE_PROVIDER_KEYS
              if isinstance(source.get(k), str) and source[k].strip()}
    if url := values.get("ANTHROPIC_BASE_URL"):
        parsed = urlsplit(url)
        if not parsed.hostname or parsed.username or parsed.password or not (
            parsed.scheme == "https" or parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")
        ):
            raise ValueError("Claude Code 服务地址必须使用 HTTPS 或本机地址")
        if not (values.get("ANTHROPIC_AUTH_TOKEN") or values.get("ANTHROPIC_API_KEY")):
            raise ValueError("Claude Code 自定义服务缺少认证信息，请检查本机供应商配置")
    return values


def claude_models(env: dict[str, str]) -> list[dict]:
    models = dict.fromkeys(env[k] for k in CLAUDE_MODELS if env.get(k))
    return [{"id": model, "name": model, "isDefault": model == env.get("ANTHROPIC_MODEL")} for model in models]


def runtime_env(instance_id: str, instance: NewInstance) -> dict[str, str]:
    root = (get_data_dir() / "providers").resolve()
    home_name = {
        "codex": "codex-home", "claude-code-cli": "claude-home", "deepseek-harness": "dsh-home",
        "opencode": "opencode-home", "pi": "pi-home", "cursor": "cursor-home", "muse": "muse-home",
    }.get(instance.driverKind, "acp-home")
    home = root / instance_id / home_name
    if home.resolve() != home or home.parent.parent != root:
        raise ValueError("Invalid provider home")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    required = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "PATHEXT", "LANG",
                "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "HOME", "USERPROFILE"}
    env = build_sandbox_env({k: v for k, v in os.environ.items() if k.upper() in required}, instance.env)
    # Instances with an explicit API key stay isolated so they do not mix with local CLI OAuth credentials.
    inherit = instance.config.homeMode == "inherit_user" and not instance.apiKey
    if not inherit:
        env.update(HOME=str(home), USERPROFILE=str(home))
    if instance.driverKind == "codex":
        layout = home / ("shadow" if inherit else "isolated")
        layout.mkdir(exist_ok=True, mode=0o700)
        if layout.resolve() != layout:
            raise ValueError("Invalid Codex profile directory")
        if inherit:
            source = Path(instance.config.homePath or Path.home() / ".codex") / "auth.json"
            if source.is_file():
                with tempfile.NamedTemporaryFile(dir=layout, delete=False) as tmp:
                    try:
                        with source.open("rb") as credentials:
                            shutil.copyfileobj(credentials, tmp)
                        tmp.close()
                        os.replace(tmp.name, layout / "auth.json")
                    finally:
                        tmp.close()
                        Path(tmp.name).unlink(missing_ok=True)
            else:
                (layout / "auth.json").unlink(missing_ok=True)
        env.update(CODEX_HOME=str(layout), CODEX_SQLITE_HOME=str(layout))
        if instance.apiKey:
            env["OPENAI_API_KEY"] = instance.apiKey
    elif instance.driverKind == "claude-code-cli":
        env["CLAUDE_CONFIG_DIR"] = str(Path(instance.config.homePath or Path.home() / ".claude") if inherit else home)
        if inherit:
            for key, value in _claude_settings(Path(env["CLAUDE_CONFIG_DIR"]), instance).items():
                env.setdefault(key, value)
        if instance.apiKey:
            env["ANTHROPIC_API_KEY"] = instance.apiKey
        if instance.config.apiBaseUrl:
            env["ANTHROPIC_BASE_URL"] = instance.config.apiBaseUrl
    elif instance.driverKind == "pi":
        agent_dir = Path(instance.config.homePath or Path.home() / ".pi" / "agent") if inherit else home / "agent"
        agent_dir.mkdir(exist_ok=True, parents=True)
        env["PI_CODING_AGENT_DIR"] = str(agent_dir)
        if instance.apiKey:
            env["PI_API_KEY"] = instance.apiKey
    elif instance.driverKind == "opencode":
        if not inherit:
            config = home / "config"
            config.mkdir(exist_ok=True)
            env.update(XDG_CONFIG_HOME=str(config), XDG_DATA_HOME=str(home / "data"),
                       XDG_CACHE_HOME=str(home / "cache"), XDG_STATE_HOME=str(home / "state"))
        if instance.apiKey:
            env["OPENCODE_API_KEY"] = instance.apiKey
    elif instance.driverKind == "cursor":
        if not inherit:
            env["CURSOR_CONFIG_DIR"] = str(home)
        if instance.apiKey:
            env["CURSOR_API_KEY"] = instance.apiKey
    elif instance.driverKind == "muse":
        muse_home = Path(instance.config.homePath or Path.home() / ".muse") if inherit else home
        muse_home.mkdir(exist_ok=True, parents=True)
        env.update(MUSE_HOME=str(muse_home), MUSE_NO_AUTO_UPDATE="1")
        if instance.apiKey:
            env["MUSE_API_KEY"] = instance.apiKey
    else:
        profile = str(Path(instance.config.homePath or Path.home()).resolve()) if inherit else str(home)
        env.update(HOME=profile, USERPROFILE=profile)
        if not inherit:
            config = home / "config"
            config.mkdir(exist_ok=True)
            env.update(XDG_CONFIG_HOME=str(config), XDG_DATA_HOME=str(home / "data"),
                       XDG_CACHE_HOME=str(home / "cache"), APPDATA=str(config), LOCALAPPDATA=str(home / "data"))
        if instance.driverKind == "antigravity":
            env.update(GEMINI_HOME=str(Path(profile) / ".gemini"), AGY_ACP_FORCE_FILE_STORAGE="1",
                       AGY_CLI_DISABLE_AUTO_UPDATE="true")
            env.setdefault("SSH_CONNECTION", "127.0.0.1 0 127.0.0.1 0")
            if instance.apiKey:
                env["GOOGLE_API_KEY"] = instance.apiKey
        elif instance.driverKind == "workbuddy" and instance.apiKey:
            env["CODEBUDDY_API_KEY"] = instance.apiKey
        elif instance.driverKind == "deepseek-harness":
            dsh_home = Path(instance.config.homePath or Path.home() / ".dsh").resolve() if inherit else home
            env["DSH_HOME"] = str(dsh_home)
            if instance.apiKey:
                env["DEEPSEEK_API_KEY"] = instance.apiKey
            if instance.config.apiBaseUrl:
                env["DEEPSEEK_BASE_URL"] = instance.config.apiBaseUrl
    return env


def continuation_key(instance: NewInstance, cwd: str, options: dict) -> str:
    payload = [instance.model_dump(exclude={"displayName", "accentColor", "enabled"}), cwd, options]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def inherited_account_identity(instance: NewInstance) -> str | None:
    if instance.config.homeMode != "inherit_user" or instance.apiKey or instance.driverKind not in ("codex", "claude-code-cli"):
        return None
    codex = instance.driverKind == "codex"
    directory = Path(instance.config.homePath or Path.home() / (".codex" if codex else ".claude"))
    credential = directory / ("auth.json" if codex else ".credentials.json")
    try:
        with credential.open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()
    except FileNotFoundError:
        return None


provider_instances = ProviderInstanceManager()
