"""Multi-host execution backend registry and lifecycle manager."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from agy_tg.acp_client import AcpClient
from agy_tg.auth import scrub_sensitive_text
from agy_tg.config import Settings
from agy_tg.host_config import load_host_configs
from agy_tg.host_types import LOCAL_HOST_ID, HostConfig, HostHealth, HostTransport
from agy_tg.local_transport import LocalTransport
from agy_tg.worker_pool import WorkerPool

__all__ = [
    "HostBackend",
    "HostRegistry",
    "ReloadReport",
    "TransportFactory",
    "load_host_configs",
]

TransportFactory = Callable[[HostConfig], HostTransport]


@dataclass(frozen=True, slots=True)
class ReloadReport:
    """Summary of a live `hosts.toml` hot-reload without restarting the bridge."""

    added: tuple[str, ...] = ()
    updated: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    deferred: tuple[str, ...] = ()
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error


def _build_remote_backend(
    cfg: HostConfig, ssh_transport_factory: TransportFactory | None
) -> HostBackend:
    if ssh_transport_factory is None:
        from agy_tg.ssh_transport import SshTransport

        transport: HostTransport = SshTransport(cfg)
    else:
        transport = ssh_transport_factory(cfg)
    remote_acp = AcpClient(
        cfg.agy_bin,
        command=transport.acp_command(),
        check_binary_stale=False,
        start_timeout=max(15.0, float(cfg.connect_timeout_sec + 25)),
    )
    remote_pool = WorkerPool(remote_acp, max_live_workers=cfg.max_live_workers)
    return HostBackend(
        config=cfg,
        transport=transport,
        acp=remote_acp,
        pool=remote_pool,
        health=HostHealth(online=True),
    )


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


class HostRegistry:
    """Registry owning local + configured remote HostBackend instances."""

    def __init__(
        self,
        backends: list[HostBackend],
        *,
        ssh_transport_factory: TransportFactory | None = None,
    ) -> None:
        if not backends:
            raise ValueError("HostRegistry requires at least one backend")
        self._backends: dict[str, HostBackend] = {b.host_id: b for b in backends}
        if LOCAL_HOST_ID not in self._backends:
            raise ValueError("HostRegistry must include the 'local' backend")
        self._ssh_transport_factory = ssh_transport_factory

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
            backends.append(_build_remote_backend(cfg, ssh_transport_factory))
        return cls(backends, ssh_transport_factory=ssh_transport_factory)

    async def reload_from_settings(
        self,
        settings: Settings,
        *,
        active_turn_hosts: set[str] | frozenset[str] = frozenset(),
    ) -> ReloadReport:
        """Hot-reload `hosts.toml` fail-closed without interrupting hosts with active turns."""
        try:
            configs = load_host_configs(settings)
        except Exception as exc:
            return ReloadReport(error=scrub_sensitive_text(str(exc))[:180])

        desired = {c.host_id: c for c in configs}
        added: list[str] = []
        updated: list[str] = []
        removed: list[str] = []
        deferred: list[str] = []

        if (local_cfg := desired.get(LOCAL_HOST_ID)) is not None:
            self._backends[LOCAL_HOST_ID].config = local_cfg
            self._backends[LOCAL_HOST_ID].pool.set_max_live_workers(local_cfg.max_live_workers)

        for hid, cfg in desired.items():
            if hid == LOCAL_HOST_ID:
                continue
            existing = self._backends.get(hid)
            if existing is None:
                self._backends[hid] = _build_remote_backend(cfg, self._ssh_transport_factory)
                added.append(hid)
            elif existing.config != cfg:
                if hid in active_turn_hosts:
                    deferred.append(hid)
                else:
                    await existing.acp.stop()
                    self._backends[hid] = _build_remote_backend(cfg, self._ssh_transport_factory)
                    updated.append(hid)

        for hid in list(self._backends):
            if hid == LOCAL_HOST_ID or hid in desired:
                continue
            if hid in active_turn_hosts:
                deferred.append(hid)
            else:
                old = self._backends.pop(hid)
                await old.acp.stop()
                removed.append(hid)

        to_probe = [*added, *updated]
        if to_probe:
            await asyncio.gather(*(self.refresh_health(h) for h in to_probe))
        return ReloadReport(
            added=tuple(added),
            updated=tuple(updated),
            removed=tuple(removed),
            deferred=tuple(deferred),
        )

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
