from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import platform
import re
import shutil
import tarfile
import tempfile
import time
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

import httpx

from app.config import get_data_dir

REGISTRY_URL = "https://cdn.agentclientprotocol.com/registry/v1/latest/registry.json"
INDEX_LIMIT = 1024 * 1024
ARCHIVE_LIMIT = 256 * 1024 * 1024
EXTRACT_LIMIT = 512 * 1024 * 1024
INDEX_TIMEOUT = 30
ARCHIVE_TIMEOUT = 900
PINNED = re.compile(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*@\d+\.\d+\.\d+(?:-[a-z0-9.-]+)?(?:\+[a-z0-9.-]+)?", re.I)
SEGMENT = re.compile(r"[a-z0-9][a-z0-9._+-]{0,127}", re.I)


async def download(url: str, limit: int, *, timeout: float = INDEX_TIMEOUT) -> bytes:
    async with httpx.AsyncClient(timeout=20, follow_redirects=False, trust_env=False) as client:
        async with asyncio.timeout(timeout):
            for _ in range(6):
                parsed = urlsplit(url)
                if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                    raise ValueError("Registry downloads require HTTPS")
                async with client.stream("GET", url) as response:
                    if response.is_redirect:
                        url = str(response.url.join(response.headers["location"]))
                        continue
                    response.raise_for_status()
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > limit:
                            raise ValueError("Registry download exceeded its size limit")
                    return bytes(data)
    raise ValueError("Too many registry download redirects")


def archive_path(root: Path, raw: str) -> Path:
    name = PurePosixPath(raw)
    if name.is_absolute() or not name.parts or any(
        part in ("..", ".") or part.rstrip(" .") != part or not part or re.search(r'[<>:"\\|?*\x00-\x1f]', part)
        or re.fullmatch(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])", part.split(".")[0], re.I)
        for part in name.parts
    ):
        raise ValueError("Unsafe registry archive path")
    target = root.joinpath(*name.parts).resolve()
    if not target.is_relative_to(root.resolve()):
        raise ValueError("Registry archive escapes its installation directory")
    return target


def extract_archive(data: bytes, sha256: str, root: Path) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", sha256, re.I) or hashlib.sha256(data).hexdigest() != sha256.lower():
        raise ValueError("Registry archive checksum mismatch")
    remaining = EXTRACT_LIMIT

    def write(name, size, directory, source, mode):
        nonlocal remaining
        target = archive_path(root, name)
        if directory:
            target.mkdir(parents=True, exist_ok=True)
            return
        remaining -= size
        if remaining < 0:
            raise ValueError("Registry archive exceeded its extraction size limit")
        target.parent.mkdir(parents=True, exist_ok=True)
        with source as entry, target.open("xb") as handle:
            shutil.copyfileobj(entry, handle)
        target.chmod(0o700 if mode & 0o111 else 0o600)

    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if len(archive.infolist()) > 10000:
                raise ValueError("Registry archive contains too many entries")
            for entry in archive.infolist():
                mode = entry.external_attr >> 16
                if mode & 0o170000 not in (0, 0o100000, 0o040000):
                    raise ValueError("Registry archives must contain regular files and directories")
                write(entry.filename, entry.file_size, entry.is_dir(), archive.open(entry) if not entry.is_dir() else None, mode)
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
            for index, entry in enumerate(archive):
                if index >= 10000 or not (entry.isfile() or entry.isdir()):
                    raise ValueError("Registry archives must contain at most 10000 regular files and directories")
                if entry.isdir() and entry.name in (".", "./"):
                    continue
                write(entry.name, entry.size, entry.isdir(), archive.extractfile(entry), entry.mode)


async def finish_filesystem_step(action: Callable, *args) -> None:
    work = asyncio.create_task(asyncio.to_thread(action, *args))
    try:
        await asyncio.shield(work)
    except asyncio.CancelledError:
        await asyncio.gather(work, return_exceptions=True)
        raise


class AcpRegistryManager:
    def __init__(self) -> None:
        self.cache: tuple[float, list[dict]] | None = None
        self.index_lock = asyncio.Lock()
        self.install_locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = WeakValueDictionary()

    async def agents(self) -> list[dict]:
        async with self.index_lock:
            if self.cache and self.cache[0] > time.monotonic():
                return self.cache[1]
            payload = json.loads(await download(REGISTRY_URL, INDEX_LIMIT))
            agents = payload.get("agents")
            if not isinstance(agents, list) or not all(isinstance(a, dict) for a in agents):
                raise ValueError("Invalid ACP Registry index")
            self.cache = (time.monotonic() + 300, agents)
            return agents

    def directory(self, agent_id: str, version: str) -> Path:
        if not SEGMENT.fullmatch(agent_id) or not SEGMENT.fullmatch(version):
            raise ValueError("Invalid managed ACP agent or version")
        root = get_data_dir() / "providers" / "acp-managed"
        target = root / agent_id / version
        if target.resolve() != target:
            raise ValueError("Invalid managed ACP installation path")
        return target

    def command(self, agent_id: str, version: str) -> tuple[list[str], dict[str, str]]:
        directory = self.directory(agent_id, version)
        manifest = directory / ".agenthub-launch.json"
        if not manifest.is_file() or manifest.is_symlink():
            raise FileNotFoundError("Prepare this ACP Registry version first")
        data = json.loads(manifest.read_text(encoding="utf-8"))
        args = data["args"]
        if data["kind"] == "binary":
            return [str(archive_path(directory, data["command"])), *args], data["env"]
        package = data["package"]
        if not PINNED.fullmatch(package) or data["kind"] not in ("npx", "uvx"):
            raise ValueError("Managed ACP package requires an exact version")
        if data["kind"] == "uvx":
            command = ["uvx", "--from", package.replace("@", "==", 1), package.split("@", 1)[0], *args]
            return command, {**data["env"], "UV_CACHE_DIR": str(directory / "uv-cache")}
        return ["npx", "--yes", "--", package, *args], {**data["env"], "npm_config_cache": str(directory / "npm-cache")}

    async def prepare(self, agent_id: str, version: str | None, distribution: str | None) -> dict:
        entry = next((a for a in await self.agents() if a.get("id") == agent_id and
                      (version is None or a.get("version") == version)), None)
        if entry is None:
            raise LookupError("ACP Registry agent version not found")
        version = entry["version"]
        target = self.directory(agent_id, version)
        variants = entry.get("distribution", {})
        arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
        host = f"{platform.system().lower()}-{arch}"
        native = variants.get("binary", {}).get(host)
        kind = distribution or ("binary" if native and native.get("sha256") else
                                "npx" if "npx" in variants else "uvx" if "uvx" in variants else "binary")
        variant = native if kind == "binary" else variants.get(kind)
        if not isinstance(variant, dict):
            raise ValueError("Distribution is unavailable for this platform")
        manifest = {"kind": kind, "args": variant.get("args") or [], "env": variant.get("env") or {}}
        if not isinstance(manifest["args"], list) or not all(isinstance(a, str) for a in manifest["args"]) or not isinstance(manifest["env"], dict) or not all(isinstance(v, str) for v in manifest["env"].values()):
            raise ValueError("Invalid registry launch configuration")
        lock = self.install_locks.setdefault((agent_id.casefold(), version.casefold()), asyncio.Lock())
        async with lock:
            if target.exists():
                self.command(agent_id, version)
                installed = json.loads((target / ".agenthub-launch.json").read_text(encoding="utf-8"))
                if installed["kind"] != kind:
                    raise ValueError("Uninstall the current distribution before switching")
                return {"agentId": agent_id, "version": version, "distribution": kind}
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=target.parent, prefix=".prepare-") as staging:
                root = Path(staging) / "install"
                root.mkdir()
                if kind == "binary":
                    checksum = variant.get("sha256") or ""
                    if not re.fullmatch(r"[0-9a-f]{64}", checksum, re.I):
                        raise ValueError("Registry binary requires SHA-256")
                    data = await download(variant["archive"], ARCHIVE_LIMIT, timeout=ARCHIVE_TIMEOUT)
                    await finish_filesystem_step(extract_archive, data, checksum, root)
                    manifest["command"] = variant["cmd"]
                    executable = archive_path(root, manifest["command"])
                    if not executable.is_file():
                        raise ValueError("Registry archive did not contain its declared command")
                    executable.chmod(0o700)
                else:
                    package = variant.get("package", "").replace("==", "@", 1)
                    if not PINNED.fullmatch(package) or (kind == "uvx" and package.startswith("@")):
                        raise ValueError("Managed ACP package requires an exact version")
                    manifest["package"] = package
                with (root / ".agenthub-launch.json").open("x", encoding="utf-8") as handle:
                    json.dump(manifest, handle)
                os.replace(root, target)
        return {"agentId": agent_id, "version": version, "distribution": kind}

    async def uninstall(self, agent_id: str, version: str) -> None:
        target = self.directory(agent_id, version)
        lock = self.install_locks.setdefault((agent_id.casefold(), version.casefold()), asyncio.Lock())
        async with lock:
            self.command(agent_id, version)
            await finish_filesystem_step(shutil.rmtree, target)


acp_registry = AcpRegistryManager()
