"""Typed multi-host execution backend contracts and configuration validation."""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from agy_tg.acp_types import ModelChoice
    from agy_tg.artifacts import ArtifactInfo
    from agy_tg.project_blank import ProjectDraft
    from agy_tg.quota import QuotaRow
    from agy_tg.store import SessionRecord

LOCAL_HOST_ID = "local"
HostKind = Literal["local", "ssh"]

_HOST_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
_SSH_TARGET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")


def is_valid_host_id(host_id: str) -> bool:
    """Return True when host_id is a safe lowercase identifier."""
    return bool(_HOST_ID_RE.fullmatch(host_id))


def is_valid_ssh_target(target: str) -> bool:
    """Return True when ssh_target is non-empty, safe, and cannot inject SSH flags."""
    return bool(_SSH_TARGET_RE.fullmatch(target)) and not target.startswith("-")


@dataclass(frozen=True, slots=True)
class HostConfig:
    """Static configuration for one owner execution host (local or SSH remote)."""

    host_id: str
    kind: HostKind = "local"
    label: str = ""
    ssh_target: str = ""
    identity_file: str | None = None
    known_hosts: str | None = None
    projects_root: str = ""
    brain_root: str = ""
    scratch_dir: str = ""
    agy_bin: str = ""
    max_live_workers: int = 2
    connect_timeout_sec: int = 5
    io_timeout_sec: int = 15
    enabled: bool = True

    def __post_init__(self) -> None:
        if not is_valid_host_id(self.host_id):
            raise ValueError(f"Invalid host_id: {self.host_id!r}")
        if self.kind not in ("local", "ssh"):
            raise ValueError(f"Unsupported host kind for {self.host_id}: {self.kind!r}")
        if self.kind == "ssh" and not is_valid_ssh_target(self.ssh_target):
            raise ValueError(f"Invalid ssh_target for host {self.host_id}: {self.ssh_target!r}")
        if self.max_live_workers < 1:
            raise ValueError(f"max_live_workers must be >= 1 for host {self.host_id}")
        if self.connect_timeout_sec < 1:
            raise ValueError(f"connect_timeout_sec must be >= 1 for host {self.host_id}")
        if self.io_timeout_sec < 1:
            raise ValueError(f"io_timeout_sec must be >= 1 for host {self.host_id}")

    @property
    def display_label(self) -> str:
        """Human-friendly display name falling back to host_id."""
        return self.label.strip() or self.host_id


@dataclass(frozen=True, slots=True)
class HostHealth:
    """Snapshot of a host's reachability and runtime metadata."""

    online: bool
    checked_at: float = 0.0
    latency_ms: float | None = None
    error: str = ""
    agy_version: str = ""


@dataclass(frozen=True, slots=True)
class RemoteFileStat:
    """Verified regular file metadata returned by a HostTransport."""

    path: str
    name: str
    size: int


class HostTransport(Protocol):
    """Transport seam abstracting local filesystem vs bounded-timeout SSH operations."""

    @property
    def host_id(self) -> str: ...

    @property
    def is_local(self) -> bool: ...

    @property
    def projects_root(self) -> str: ...

    @property
    def brain_root(self) -> str: ...

    @property
    def scratch_dir(self) -> str: ...

    def acp_command(self) -> tuple[str, ...]: ...

    async def list_projects(self) -> list[str]: ...

    async def resolve_dir(self, raw: str, *, create_if_new: bool = False) -> str: ...

    async def ensure_scratch_dir(self) -> str: ...

    async def dir_exists_nonempty(self, group: str, slug: str) -> bool: ...

    async def scaffold_project(self, draft: ProjectDraft) -> str: ...

    async def upload_file(self, session_id: str, filename: str, data: bytes) -> str: ...

    async def list_artifacts(self, session_id: str) -> list[ArtifactInfo]: ...

    async def filter_safe_files(
        self, candidates: list[str], allowed_roots: tuple[str, ...]
    ) -> list[RemoteFileStat]: ...

    async def read_file(
        self, path: str, *, allowed_roots: tuple[str, ...], max_bytes: int
    ) -> bytes: ...

    async def check_health(self) -> HostHealth: ...

    async def fetch_quota(self) -> list[QuotaRow]: ...

    async def list_cli_models(self) -> list[ModelChoice]: ...


def label_host_cwd(projects_root: str, cwd: str) -> str:
    """Format a POSIX workspace path relative to projects_root when possible."""
    root_norm = projects_root.rstrip("/")
    if root_norm and cwd.startswith(root_norm + "/"):
        return cwd[len(root_norm) + 1 :]
    return posixpath.basename(cwd.rstrip("/")) or cwd


def session_allowed_roots(transport: HostTransport, rec: SessionRecord) -> tuple[str, ...]:
    """Build owner allowed root directory paths for a session on the given transport."""
    from agy_tg.attachments import is_valid_session_id

    roots: list[str] = []
    if is_valid_session_id(rec.session_id) and transport.brain_root:
        roots.append(posixpath.join(transport.brain_root, rec.session_id))
    if rec.cwd:
        roots.append(rec.cwd)
    if transport.scratch_dir:
        roots.append(transport.scratch_dir)
    roots.extend(d for d in rec.extra_dirs if d)
    return tuple(roots)
