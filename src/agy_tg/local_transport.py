"""Local filesystem and process HostTransport implementation."""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

from agy_tg.acp_types import ModelChoice, parse_cli_models
from agy_tg.artifacts import ArtifactInfo, discover_artifacts
from agy_tg.attachments import is_safe_path, is_valid_session_id, read_file_nofollow
from agy_tg.commands import discover_projects
from agy_tg.host_types import HostConfig, HostHealth, RemoteFileStat
from agy_tg.project_blank import ProjectDraft, scaffold_project
from agy_tg.quota import QuotaRow, fetch_quota

_SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9._-]")


class LocalTransport:
    """HostTransport backed directly by the primary host's local filesystem and CLI."""

    def __init__(self, config: HostConfig) -> None:
        self._cfg = config
        self._projects_root = Path(config.projects_root).expanduser()
        self._brain_root = Path(config.brain_root).expanduser()
        self._scratch_dir = Path(config.scratch_dir).expanduser()
        self._agy_bin = config.agy_bin

    @property
    def host_id(self) -> str:
        return self._cfg.host_id

    @property
    def is_local(self) -> bool:
        return True

    @property
    def projects_root(self) -> str:
        return str(self._projects_root)

    @property
    def brain_root(self) -> str:
        return str(self._brain_root)

    @property
    def scratch_dir(self) -> str:
        return str(self._scratch_dir)

    def acp_command(self) -> tuple[str, ...]:
        return (
            self._agy_bin,
            "acp",
            "--dangerously-skip-permissions",
            "--process-per-session",
        )

    async def list_projects(self) -> list[str]:
        return await asyncio.to_thread(discover_projects, self._projects_root)

    def resolve_dir_sync(self, raw: str, *, create_if_new: bool = False) -> Path:
        cand = Path(raw).expanduser()
        cand = cand if cand.is_absolute() else self._projects_root / raw
        if create_if_new and not cand.exists():
            cand.mkdir(parents=True, exist_ok=True)
        return cand

    async def resolve_dir(self, raw: str, *, create_if_new: bool = False) -> str:
        return str(await asyncio.to_thread(self.resolve_dir_sync, raw, create_if_new=create_if_new))

    async def ensure_scratch_dir(self) -> str:
        def _mk() -> str:
            self._scratch_dir.mkdir(parents=True, exist_ok=True)
            return str(self._scratch_dir)

        return await asyncio.to_thread(_mk)

    async def dir_exists_nonempty(self, group: str, slug: str) -> bool:
        def _check() -> bool:
            target = (self._projects_root / group / slug) if group else (self._projects_root / slug)
            return target.exists() and (not target.is_dir() or any(target.iterdir()))

        return await asyncio.to_thread(_check)

    async def scaffold_project(self, draft: ProjectDraft) -> str:
        dest = await scaffold_project(self._projects_root, draft)
        return str(dest)

    async def upload_file(self, session_id: str, filename: str, data: bytes) -> str:
        if not is_valid_session_id(session_id):
            raise ValueError("Invalid session_id for upload")
        raw_name = Path(filename or "upload.bin").name
        safe_name = _SAFE_NAME_RE.sub("_", raw_name) or "upload.bin"

        def _write() -> str:
            dest_dir = self._brain_root / session_id / ".user_uploaded"
            dest_dir.mkdir(parents=True, exist_ok=True)
            target = dest_dir / safe_name
            if target.exists():
                stem, suffix = target.stem, target.suffix
                counter = 1
                while (cand := dest_dir / f"{stem}_{counter}{suffix}").exists():
                    counter += 1
                target = cand
            target.write_bytes(data)
            return str(target)

        return await asyncio.to_thread(_write)

    async def list_artifacts(self, session_id: str) -> list[ArtifactInfo]:
        return await asyncio.to_thread(discover_artifacts, self._brain_root, session_id)

    def _resolve_roots(self, allowed_roots: tuple[str, ...]) -> tuple[Path, ...]:
        resolved: list[Path] = []
        for raw in allowed_roots:
            cand = Path(raw).expanduser()
            try:
                if cand.exists():
                    resolved.append(cand.resolve())
            except OSError:
                continue
        return tuple(resolved)

    async def filter_safe_files(
        self, candidates: list[str], allowed_roots: tuple[str, ...]
    ) -> list[RemoteFileStat]:
        def _scan() -> list[RemoteFileStat]:
            roots = self._resolve_roots(allowed_roots)
            out: list[RemoteFileStat] = []
            seen: set[Path] = set()
            for raw in candidates:
                safe = is_safe_path(Path(raw), roots)
                if safe is None or safe in seen:
                    continue
                try:
                    size = safe.stat().st_size
                except OSError:
                    continue
                seen.add(safe)
                out.append(RemoteFileStat(path=str(safe), name=safe.name, size=size))
            return out

        return await asyncio.to_thread(_scan)

    async def read_file(
        self, path: str, *, allowed_roots: tuple[str, ...], max_bytes: int
    ) -> bytes:
        def _read() -> bytes:
            roots = self._resolve_roots(allowed_roots)
            safe = is_safe_path(Path(path), roots)
            if safe is None:
                raise FileNotFoundError(f"Blocked or missing path: {Path(path).name}")
            return read_file_nofollow(safe, max_bytes=max_bytes)

        return await asyncio.to_thread(_read)

    async def check_health(self) -> HostHealth:
        started = time.monotonic()
        version = ""
        try:
            proc = await asyncio.create_subprocess_exec(
                self._agy_bin,
                "--version",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5.0)
            if proc.returncode == 0:
                version = stdout.decode("utf-8", errors="replace").strip().splitlines()[0][:64]
        except Exception:
            version = ""
        latency = (time.monotonic() - started) * 1000.0
        return HostHealth(
            online=True,
            checked_at=time.monotonic(),
            latency_ms=round(latency, 1),
            agy_version=version,
        )

    async def fetch_quota(self) -> list[QuotaRow]:
        return await fetch_quota(self._agy_bin)

    async def list_cli_models(self) -> list[ModelChoice]:
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                self._agy_bin,
                "models",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
            if proc.returncode == 0:
                return parse_cli_models(stdout.decode("utf-8", errors="replace"))
        except TimeoutError:
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
        except Exception:
            pass
        return []
