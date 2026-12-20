"""Hardened SSH argv builders and remote FS JSON payload parsers."""

from __future__ import annotations

import asyncio
import shlex
from pathlib import Path
from typing import Any

from agy_tg.artifacts import ArtifactInfo
from agy_tg.host_types import HostConfig, RemoteFileStat

REMOTE_PATH_PREFIX = (
    'PATH="$HOME/.local/bin:$HOME/.local/share/mise/shims:/opt/homebrew/bin:/usr/local/bin:$PATH"'
)


def with_remote_path(remote_cmd: str) -> str:
    """Prefix a remote POSIX command with common user/Homebrew/mise bin directories."""
    return f"{REMOTE_PATH_PREFIX} {remote_cmd}"


def remote_bin_expr(agy_bin: str) -> str:
    """Return a safe POSIX shell expression for the remote agy binary path."""
    if agy_bin.startswith("~/"):
        return f'"$HOME"/{shlex.quote(agy_bin[2:])}'
    return shlex.quote(agy_bin)


def build_ssh_base_argv(cfg: HostConfig) -> tuple[str, ...]:
    """Build hardened, non-interactive SSH argv prefix (never StrictHostKeyChecking=no)."""
    argv: list[str] = [
        "ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
        "-o",
        f"ConnectTimeout={cfg.connect_timeout_sec}",
    ]
    if cfg.identity_file:
        argv.extend(["-i", cfg.identity_file, "-o", "IdentitiesOnly=yes"])
    if cfg.known_hosts:
        argv.extend(["-o", f"UserKnownHostsFile={cfg.known_hosts}"])
    argv.extend(["--", cfg.ssh_target])
    return tuple(argv)


def parse_remote_artifacts(raw_items: Any) -> list[ArtifactInfo]:
    """Parse ArtifactInfo list returned by the remote FS helper."""
    if not isinstance(raw_items, list):
        return []
    return [
        ArtifactInfo(
            path=Path(str(item["path"])),
            name=str(item["name"]),
            size=int(item["size"]),
            summary=str(item.get("summary", "")),
            user_facing=bool(item.get("user_facing", True)),
            request_feedback=bool(item.get("request_feedback", False)),
            updated_ts=float(item.get("updated_ts", 0.0)),
        )
        for item in raw_items
        if isinstance(item, dict)
    ]


def parse_remote_file_stats(raw_items: Any) -> list[RemoteFileStat]:
    """Parse RemoteFileStat list returned by filter_safe_files."""
    if not isinstance(raw_items, list):
        return []
    return [
        RemoteFileStat(path=str(it["path"]), name=str(it["name"]), size=int(it["size"]))
        for it in raw_items
        if isinstance(it, dict)
    ]


async def run_ssh_command(
    base_argv: tuple[str, ...],
    host_id: str,
    remote_cmd: str,
    *,
    stdin_bytes: bytes | None = None,
    timeout: float = 15.0,
) -> tuple[int, bytes, bytes]:
    """Execute one remote command over SSH with bounded timeout and kill on hang."""
    stdin_mode = asyncio.subprocess.PIPE if stdin_bytes is not None else asyncio.subprocess.DEVNULL
    proc = await asyncio.create_subprocess_exec(
        *base_argv,
        remote_cmd,
        stdin=stdin_mode,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(stdin_bytes), timeout=timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError(f"SSH host '{host_id}' timed out after {timeout:.0f}s") from None
    return (proc.returncode if proc.returncode is not None else 1, stdout, stderr)
