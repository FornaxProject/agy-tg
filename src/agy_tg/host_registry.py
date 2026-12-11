"""Multi-host execution backend registry, config loader, and lifecycle manager."""

from __future__ import annotations

import asyncio
import json
import os
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import structlog

from agy_tg.acp_client import AcpClient
from agy_tg.auth import scrub_sensitive_text
from agy_tg.config import Settings
from agy_tg.host_types import LOCAL_HOST_ID, HostConfig, HostHealth, HostKind, HostTransport
from agy_tg.local_transport import LocalTransport
from agy_tg.worker_pool import WorkerPool

log = structlog.get_logger(__name__)

TransportFactory = Callable[[HostConfig], HostTransport]


@dataclass(slots=True)
class HostBackend:
    """Live runtime bundle for one owner execution host."""

    config: HostConfig
    transport: HostTransport
    acp: AcpClient
    pool: WorkerPool
    health: HostHealth = field(default_factory=lambda: HostHealth(online=True))
    project_cache: list[str] = field(default_factory=list)

    @property
    def host_id(self) -> str:
        return self.config.host_id

    @property
    def is_local(self) -> bool:
        return self.config.kind == "local"

    @property
    def display_label(self) -> str:
        return self.config.display_label

    def mark_online(self, *, latency_ms: float | None = None, version: str = "") -> None:
        self.health = HostHealth(
            online=True,
            checked_at=time.monotonic(),
            latency_ms=latency_ms if latency_ms is not None else self.health.latency_ms,
            agy_version=version or self.health.agy_version,
        )

    def mark_offline(self, error: str) -> None:
        self.health = HostHealth(
            online=False,
            checked_at=time.monotonic(),
            error=scrub_sensitive_text(error)[:200],
            agy_version=self.health.agy_version,
        )


def _default_local_config(
    settings: Settings, overrides: dict[str, Any] | None = None
) -> HostConfig:
    ov = overrides or {}
    return HostConfig(
        host_id=LOCAL_HOST_ID,
        kind="local",
        label=str(ov.get("label") or LOCAL_HOST_ID),
        projects_root=str(ov.get("projects_root") or settings.projects_root),
        brain_root=str(ov.get("brain_root") or settings.brain_root),
        scratch_dir=str(ov.get("scratch_dir") or settings.scratch_dir),
        agy_bin=str(ov.get("agy_bin") or settings.agy_bin),
        max_live_workers=int(ov.get("max_live_workers") or settings.max_live_workers),
        enabled=True,
    )


def _parse_host_entry(host_id: str, raw: dict[str, Any], settings: Settings) -> HostConfig:
    kind_raw = str(raw.get("kind") or ("local" if host_id == LOCAL_HOST_ID else "ssh")).lower()
    if kind_raw not in ("local", "ssh"):
        raise ValueError(f"Unsupported host kind for {host_id}: {kind_raw!r}")
    kind: HostKind = "local" if kind_raw == "local" else "ssh"
    if host_id == LOCAL_HOST_ID and kind == "local":
        return _default_local_config(settings, raw)
    return HostConfig(
        host_id=host_id,
        kind=kind,
        label=str(raw.get("label") or host_id),
        ssh_target=str(raw.get("ssh_target") or ""),
        identity_file=str(raw["identity_file"]) if raw.get("identity_file") else None,
        known_hosts=str(raw["known_hosts"]) if raw.get("known_hosts") else None,
        projects_root=str(raw.get("projects_root") or "~/projects"),
        brain_root=str(raw.get("brain_root") or "~/.gemini/antigravity-cli/brain"),
        scratch_dir=str(raw.get("scratch_dir") or "~/.local/share/agy-tg/scratch-chat"),
        agy_bin=str(raw.get("agy_bin") or "~/.local/bin/agy"),
        max_live_workers=int(raw.get("max_live_workers") or settings.max_live_workers),
        connect_timeout_sec=int(raw.get("connect_timeout_sec") or 5),
        io_timeout_sec=int(raw.get("io_timeout_sec") or 15),
        enabled=bool(raw.get("enabled", True)),
    )


def load_host_configs(settings: Settings) -> list[HostConfig]:
    """Load host definitions from settings.hosts_json or settings.hosts_file with implicit local."""
    raw_map: dict[str, Any] = {}
    if settings.hosts_json:
        parsed = json.loads(settings.hosts_json)
        if not isinstance(parsed, dict):
            raise ValueError("AGY_TG_HOSTS_JSON must decode to a JSON object")
        raw_map = parsed.get("hosts", parsed) if isinstance(parsed.get("hosts"), dict) else parsed
    elif settings.hosts_file.is_file():
        try:
            mode = os.stat(settings.hosts_file).st_mode & 0o777
            if mode & 0o077:
                log.warning(
                    "hosts_file_permissive_mode",
                    path=str(settings.hosts_file),
                    mode=oct(mode),
                )
        except OSError:
            pass
        data = tomllib.loads(settings.hosts_file.read_text("utf-8"))
        hosts_tbl = data.get("hosts")
        if isinstance(hosts_tbl, dict):
            raw_map = hosts_tbl

    configs: list[HostConfig] = []
    local_raw = raw_map.get(LOCAL_HOST_ID)
    configs.append(
        _default_local_config(settings, local_raw if isinstance(local_raw, dict) else None)
    )
    for host_id, entry in raw_map.items():
        if host_id == LOCAL_HOST_ID or not isinstance(entry, dict):
            continue
        cfg = _parse_host_entry(str(host_id), entry, settings)
        if cfg.enabled:
            configs.append(cfg)
    return configs


class HostRegistry:
    """Registry owning local + configured remote HostBackend instances."""

    def __init__(self, backends: list[HostBackend]) -> None:
        if not backends:
            raise ValueError("HostRegistry requires at least one backend")
        self._backends: dict[str, HostBackend] = {b.host_id: b for b in backends}
        if LOCAL_HOST_ID not in self._backends:
            raise ValueError("HostRegistry must include the 'local' backend")

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        local_acp: AcpClient,
        local_pool: WorkerPool,
        ssh_transport_factory: TransportFactory | None = None,
    ) -> HostRegistry:
        """Build HostRegistry from Settings, attaching pre-built local ACP/pool."""
        configs = load_host_configs(settings)
        backends: list[HostBackend] = []
        for cfg in configs:
            if cfg.host_id == LOCAL_HOST_ID:
                transport: HostTransport = LocalTransport(cfg)
                backends.append(
                    HostBackend(
                        config=cfg,
                        transport=transport,
                        acp=local_acp,
                        pool=local_pool,
                        health=HostHealth(online=True),
                    )
                )
                continue
            if ssh_transport_factory is None:
                from agy_tg.ssh_transport import SshTransport

                transport = SshTransport(cfg)
            else:
                transport = ssh_transport_factory(cfg)
            remote_acp = AcpClient(
                cfg.agy_bin,
                command=transport.acp_command(),
                check_binary_stale=False,
                start_timeout=max(15.0, float(cfg.connect_timeout_sec + 25)),
            )
            remote_pool = WorkerPool(remote_acp, max_live_workers=cfg.max_live_workers)
            backends.append(
                HostBackend(
                    config=cfg,
                    transport=transport,
                    acp=remote_acp,
                    pool=remote_pool,
                    health=HostHealth(online=True),
                )
            )
        return cls(backends)

    @property
    def local(self) -> HostBackend:
        return self._backends[LOCAL_HOST_ID]

    @property
    def is_multi_host(self) -> bool:
        return len(self._backends) > 1

    def all_hosts(self) -> list[HostBackend]:
        return list(self._backends.values())

    def remote_hosts(self) -> list[HostBackend]:
        return [b for b in self._backends.values() if not b.is_local]

    def get(self, host_id: str | None) -> HostBackend | None:
        if not host_id:
            return self.local
        return self._backends.get(host_id)

    def require(self, host_id: str | None) -> HostBackend:
        backend = self.get(host_id)
        if backend is None:
            raise RuntimeError(f"Host '{host_id}' is not configured")
        return backend

    async def refresh_health(self, host_id: str) -> HostHealth:
        backend = self.require(host_id)
        try:
            health = await backend.transport.check_health()
        except Exception as exc:
            backend.mark_offline(str(exc))
            return backend.health
        backend.health = health
        return health

    async def check_remote_health(self) -> None:
        remotes = self.remote_hosts()
        if not remotes:
            return
        await asyncio.gather(*(self.refresh_health(b.host_id) for b in remotes))

    async def stop_remote_hosts(self) -> None:
        remotes = self.remote_hosts()
        if remotes:
            await asyncio.gather(*(b.acp.stop() for b in remotes), return_exceptions=True)

    async def stop_all(self) -> None:
        await asyncio.gather(
            *(b.acp.stop() for b in self._backends.values()), return_exceptions=True
        )
