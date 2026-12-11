"""Bounded-timeout SSH HostTransport implementation (Zero-Trust, no sshfs, no shell=True)."""

from __future__ import annotations

import asyncio
import base64
import json
import shlex
import time
from pathlib import Path
from typing import Any

import structlog

from agy_tg.acp_types import ModelChoice, parse_cli_models
from agy_tg.artifacts import ArtifactInfo
from agy_tg.auth import scrub_sensitive_text
from agy_tg.host_types import HostConfig, HostHealth, RemoteFileStat
from agy_tg.project_blank import ProjectDraft
from agy_tg.quota import QuotaRow, parse_usage_json
from agy_tg.remote_fs_script import REMOTE_FS_SCRIPT

log = structlog.get_logger(__name__)


def _remote_bin_expr(agy_bin: str) -> str:
    """Return a safe POSIX shell expression for the remote agy binary path."""
    if agy_bin.startswith("~/"):
        return f'"$HOME"/{shlex.quote(agy_bin[2:])}'
    return shlex.quote(agy_bin)


class SshTransport:
    """HostTransport executing ACP and remote FS helpers over non-interactive SSH."""

    def __init__(self, config: HostConfig) -> None:
        if config.kind != "ssh":
            raise ValueError(f"SshTransport requires kind='ssh', got {config.kind!r}")
        self._cfg = config
        self._resolved_projects_root = config.projects_root
        self._resolved_brain_root = config.brain_root
        self._resolved_scratch_dir = config.scratch_dir

    @property
    def host_id(self) -> str:
        return self._cfg.host_id

    @property
    def is_local(self) -> bool:
        return False

    @property
    def projects_root(self) -> str:
        return self._resolved_projects_root

    @property
    def brain_root(self) -> str:
        return self._resolved_brain_root

    @property
    def scratch_dir(self) -> str:
        return self._resolved_scratch_dir

    def ssh_base_argv(self) -> tuple[str, ...]:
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
            f"ConnectTimeout={self._cfg.connect_timeout_sec}",
        ]
        if self._cfg.identity_file:
            argv.extend(["-i", self._cfg.identity_file, "-o", "IdentitiesOnly=yes"])
        if self._cfg.known_hosts:
            argv.extend(["-o", f"UserKnownHostsFile={self._cfg.known_hosts}"])
        argv.extend(["--", self._cfg.ssh_target])
        return tuple(argv)

    def acp_command(self) -> tuple[str, ...]:
        bin_expr = _remote_bin_expr(self._cfg.agy_bin)
        remote_cmd = f"{bin_expr} acp --dangerously-skip-permissions --process-per-session"
        return (*self.ssh_base_argv(), remote_cmd)

    async def _run_ssh(
        self,
        remote_cmd: str,
        *,
        stdin_bytes: bytes | None = None,
        timeout: float | None = None,
    ) -> tuple[int, bytes, bytes]:
        eff_timeout = timeout if timeout is not None else float(self._cfg.io_timeout_sec)
        proc = await asyncio.create_subprocess_exec(
            *self.ssh_base_argv(),
            remote_cmd,
            stdin=asyncio.subprocess.PIPE
            if stdin_bytes is not None
            else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(stdin_bytes), timeout=eff_timeout
            )
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise RuntimeError(
                f"SSH host '{self.host_id}' timed out after {eff_timeout:.0f}s"
            ) from None
        return (proc.returncode if proc.returncode is not None else 1, stdout, stderr)

    async def _rpc_fs(
        self, payload: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        req_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        remote_cmd = f"python3 -c {shlex.quote(REMOTE_FS_SCRIPT)}"
        rc, stdout, stderr = await self._run_ssh(remote_cmd, stdin_bytes=req_bytes, timeout=timeout)
        if rc != 0:
            err_msg = scrub_sensitive_text(stderr.decode("utf-8", errors="replace").strip())[:220]
            raise RuntimeError(
                f"SSH host '{self.host_id}' failed ({rc}): {err_msg or 'unreachable'}"
            )
        try:
            resp = json.loads(stdout.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"SSH host '{self.host_id}' returned invalid JSON") from exc
        if not isinstance(resp, dict):
            raise RuntimeError(f"SSH host '{self.host_id}' returned malformed response")
        if not resp.get("ok"):
            err = scrub_sensitive_text(str(resp.get("error") or "remote operation failed"))[:220]
            raise RuntimeError(err)
        return resp

    async def list_projects(self) -> list[str]:
        resp = await self._rpc_fs({"op": "list_projects", "projects_root": self._cfg.projects_root})
        if isinstance(resp.get("projects_root"), str) and resp["projects_root"]:
            self._resolved_projects_root = resp["projects_root"]
        raw = resp.get("projects")
        return [str(item) for item in raw] if isinstance(raw, list) else []

    async def resolve_dir(self, raw: str, *, create_if_new: bool = False) -> str:
        resp = await self._rpc_fs(
            {
                "op": "resolve_dir",
                "projects_root": self._cfg.projects_root,
                "raw": raw,
                "create_if_new": create_if_new,
            }
        )
        return str(resp["path"])

    async def ensure_scratch_dir(self) -> str:
        resp = await self._rpc_fs({"op": "ensure_dir", "path": self._cfg.scratch_dir})
        resolved = str(resp["path"])
        self._resolved_scratch_dir = resolved
        return resolved

    async def dir_exists_nonempty(self, group: str, slug: str) -> bool:
        resp = await self._rpc_fs(
            {
                "op": "dir_exists_nonempty",
                "projects_root": self._cfg.projects_root,
                "group": group,
                "slug": slug,
            }
        )
        return bool(resp.get("exists", False))

    async def scaffold_project(self, draft: ProjectDraft) -> str:
        resp = await self._rpc_fs(
            {
                "op": "scaffold_project",
                "projects_root": self._cfg.projects_root,
                "group": draft.group,
                "slug": draft.slug,
            },
            timeout=max(25.0, float(self._cfg.io_timeout_sec)),
        )
        return str(resp["path"])

    async def upload_file(self, session_id: str, filename: str, data: bytes) -> str:
        resp = await self._rpc_fs(
            {
                "op": "upload_file",
                "brain_root": self._cfg.brain_root,
                "session_id": session_id,
                "filename": filename,
                "data_b64": base64.b64encode(data).decode("ascii"),
            },
            timeout=max(30.0, float(self._cfg.io_timeout_sec)),
        )
        return str(resp["path"])

    async def list_artifacts(self, session_id: str) -> list[ArtifactInfo]:
        resp = await self._rpc_fs(
            {"op": "list_artifacts", "brain_root": self._cfg.brain_root, "session_id": session_id}
        )
        raw_items = resp.get("items")
        if not isinstance(raw_items, list):
            return []
        out: list[ArtifactInfo] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            out.append(
                ArtifactInfo(
                    path=Path(str(item["path"])),
                    name=str(item["name"]),
                    size=int(item["size"]),
                    summary=str(item.get("summary", "")),
                    user_facing=bool(item.get("user_facing", True)),
                    request_feedback=bool(item.get("request_feedback", False)),
                    updated_ts=float(item.get("updated_ts", 0.0)),
                )
            )
        return out

    async def filter_safe_files(
        self, candidates: list[str], allowed_roots: tuple[str, ...]
    ) -> list[RemoteFileStat]:
        if not candidates:
            return []
        resp = await self._rpc_fs(
            {
                "op": "filter_safe_files",
                "candidates": candidates,
                "allowed_roots": list(allowed_roots),
            }
        )
        raw_items = resp.get("items")
        if not isinstance(raw_items, list):
            return []
        return [
            RemoteFileStat(path=str(it["path"]), name=str(it["name"]), size=int(it["size"]))
            for it in raw_items
            if isinstance(it, dict)
        ]

    async def read_file(
        self, path: str, *, allowed_roots: tuple[str, ...], max_bytes: int
    ) -> bytes:
        resp = await self._rpc_fs(
            {
                "op": "read_file",
                "path": path,
                "allowed_roots": list(allowed_roots),
                "max_bytes": max_bytes,
            },
            timeout=max(30.0, float(self._cfg.io_timeout_sec)),
        )
        raw = base64.b64decode(str(resp["data_b64"]))
        if len(raw) > max_bytes:
            raise ValueError(f"Remote file exceeds {max_bytes} byte limit")
        return raw

    async def check_health(self) -> HostHealth:
        started = time.monotonic()
        try:
            resp = await self._rpc_fs(
                {
                    "op": "health",
                    "projects_root": self._cfg.projects_root,
                    "brain_root": self._cfg.brain_root,
                    "scratch_dir": self._cfg.scratch_dir,
                    "agy_bin": self._cfg.agy_bin,
                },
                timeout=float(self._cfg.connect_timeout_sec + 5),
            )
        except Exception as exc:
            return HostHealth(
                online=False,
                checked_at=time.monotonic(),
                error=scrub_sensitive_text(str(exc))[:200],
            )
        if isinstance(resp.get("projects_root"), str) and resp["projects_root"]:
            self._resolved_projects_root = resp["projects_root"]
        if isinstance(resp.get("brain_root"), str) and resp["brain_root"]:
            self._resolved_brain_root = resp["brain_root"]
        if isinstance(resp.get("scratch_dir"), str) and resp["scratch_dir"]:
            self._resolved_scratch_dir = resp["scratch_dir"]
        latency = (time.monotonic() - started) * 1000.0
        return HostHealth(
            online=True,
            checked_at=time.monotonic(),
            latency_ms=round(latency, 1),
            agy_version=str(resp.get("agy_version") or ""),
        )

    async def fetch_quota(self) -> list[QuotaRow]:
        bin_expr = _remote_bin_expr(self._cfg.agy_bin)
        rc, stdout, stderr = await self._run_ssh(f"{bin_expr} usage --json", timeout=25.0)
        if rc != 0:
            err = scrub_sensitive_text(stderr.decode("utf-8", errors="replace").strip())[:200]
            raise RuntimeError(f"Remote quota on '{self.host_id}' failed ({rc}): {err}")
        return parse_usage_json(stdout.decode("utf-8", errors="replace"))

    async def list_cli_models(self) -> list[ModelChoice]:
        bin_expr = _remote_bin_expr(self._cfg.agy_bin)
        try:
            rc, stdout, _ = await self._run_ssh(f"{bin_expr} models", timeout=15.0)
        except Exception:
            return []
        if rc != 0:
            return []
        return parse_cli_models(stdout.decode("utf-8", errors="replace"))
