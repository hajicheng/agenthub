from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import platform
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path

from app.services.acp_registry import ARCHIVE_LIMIT, ARCHIVE_TIMEOUT, acp_registry, download, finish_filesystem_step
from app.adapters.external.rpc import RpcError, StdioClient
from app.runner.run_queue import now_ms

MANIFEST_ROOT = "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests"
AGENT_ID = "antigravity-cli"
lock = asyncio.Lock()


async def release() -> dict:
    host = platform.system().lower()
    machine = platform.machine().lower()
    arch = {"arm64": "arm64", "aarch64": "arm64", "amd64": "amd64", "x86_64": "amd64"}.get(machine)
    if not arch or host not in ("windows", "linux", "darwin"):
        raise ValueError("Antigravity CLI has no managed release for this platform")
    result = json.loads(await download(f"{MANIFEST_ROOT}/{host}_{arch}.json", 64 * 1024))
    version, checksum, url = (result.get(key, "") for key in ("version", "sha512", "url"))
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or not re.fullmatch(r"[a-f0-9]{128}", checksum, re.I):
        raise ValueError("Invalid Antigravity release manifest")
    vendor_host = "mac" if host == "darwin" else host
    cpu = "x64" if arch == "amd64" else "arm64"
    extension = "exe" if host == "windows" else "tar.gz"
    folder = f"{host}-{'x64' if arch == 'amd64' else 'arm'}"
    pattern = re.escape(f"https://storage.googleapis.com/antigravity-public/antigravity-cli/{version}-")
    pattern += r"\d+/" + re.escape(f"{folder}/cli_{vendor_host}_{cpu}.{extension}")
    if not re.fullmatch(pattern, url):
        raise ValueError("Invalid Antigravity release asset URL")
    return {"version": version, "url": url, "sha512": checksum.lower(), "archive": host != "windows"}


def binary(version: str) -> Path:
    root = acp_registry.directory(AGENT_ID, version)
    path = root / ("agy.exe" if os.name == "nt" else "antigravity")
    if not path.is_file() or path.is_symlink():
        raise FileNotFoundError("Prepare the managed Antigravity CLI release first")
    return path


def unpack(data: bytes, asset: dict, target: Path) -> None:
    if hashlib.sha512(data).hexdigest() != asset["sha512"]:
        raise ValueError("Antigravity CLI release checksum mismatch")
    if asset["archive"]:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            entry = archive.next()
            if (entry is None or entry.name != "antigravity" or not entry.isfile()
                    or entry.size > ARCHIVE_LIMIT or archive.next() is not None):
                raise ValueError("Unexpected Antigravity CLI archive")
            with archive.extractfile(entry) as source, target.open("xb") as output:
                while chunk := source.read(1024 * 1024):
                    output.write(chunk)
    else:
        target.write_bytes(data)
    target.chmod(0o700)


async def install() -> dict:
    asset = await release()
    version = asset["version"]
    target = acp_registry.directory(AGENT_ID, version)
    async with lock:
        if not target.exists():
            data = await download(asset["url"], ARCHIVE_LIMIT, timeout=ARCHIVE_TIMEOUT)
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=target.parent, prefix=".agy-") as staging:
                folder = Path(staging) / "install"
                folder.mkdir()
                executable = folder / ("agy.exe" if os.name == "nt" else "antigravity")
                await finish_filesystem_step(unpack, data, asset, executable)
                os.replace(folder, target)
        return {"version": version, "binaryPath": str(binary(version))}


class UsageProcess(StdioClient):
    async def _read(self) -> bytes:
        result = bytearray()
        while True:
            if isinstance(self.process, subprocess.Popen):
                chunk = await asyncio.to_thread(self.process.stdout.read1, 8192)
            else:
                chunk = await self.process.stdout.read(8192)
            if not chunk:
                return bytes(result)
            result.extend(chunk)
            if len(result) > 1024 * 1024:
                raise ValueError("Antigravity usage response exceeded its size limit")


async def usage(argv: list[str], cwd: str, env: dict[str, str]) -> dict:
    # The standalone command reads the CLI token layout, while ACP uses antigravity-acp.
    profile = Path(env["GEMINI_HOME"])
    source = profile / "antigravity-acp" / "antigravity-oauth-token"
    if not source.is_file() or source.resolve() != source:
        raise RpcError("Sign in to the configured Antigravity ACP profile to read usage")
    with source.open("rb") as handle:
        token = handle.read(1024 * 1024 + 1)
    if not token or len(token) > 1024 * 1024:
        raise ValueError("Invalid Antigravity profile token file")
    with tempfile.TemporaryDirectory(dir=cwd, prefix=".agy-usage-") as directory:
        home = Path(directory)
        target = home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        target.parent.mkdir(parents=True, mode=0o700)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(token)
        usage_env = {key: val for key, val in env.items()
                     if key not in ("GEMINI_HOME", "GOOGLE_API_KEY", "GEMINI_API_KEY")}
        usage_env.update(HOME=directory, USERPROFILE=directory, APPDATA=directory, LOCALAPPDATA=directory,
                         XDG_CONFIG_HOME=directory, XDG_DATA_HOME=directory, XDG_CACHE_HOME=directory)
        client = await UsageProcess.start([*argv, "usage", "--json"], directory, usage_env)
        try:
            return await read_usage(client)
        finally:
            await client.close()


async def read_usage(client: UsageProcess) -> dict:
    try:
        record = json.loads(await asyncio.wait_for(asyncio.shield(client.reader), 35))
    except ValueError as exc:
        raise RpcError("Antigravity usage request returned invalid data") from exc
    if record.get("status") != "SUCCESS":
        raise RpcError("Antigravity usage is unavailable for the configured profile")
    windows = []
    for group in record["command"]["data"]["groups"]:
        for bucket in group.get("buckets", []):
            fraction = bucket.get("remaining_fraction")
            if not isinstance(fraction, (int, float)) or not 0 <= fraction <= 1:
                continue
            windows.append({"id": bucket["id"], "group": group.get("name"), "label": bucket.get("name"),
                "window": bucket.get("window"), "usedPercent": (1 - fraction) * 100, "resetsAt": bucket.get("reset_time")})
    return {"windows": windows, "checkedAt": now_ms()}
