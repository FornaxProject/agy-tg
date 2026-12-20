"""ACP worker pool with topic-switch eviction, LRU cap, and idle GC."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Callable

import structlog

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import AcpError, AcpSessionInfo
from agy_tg.i18n import t

log = structlog.get_logger(__name__)


def is_worker_limit_error(exc: Exception) -> bool:
    """Return True when ACP reports that its live worker limit was reached."""
    return isinstance(exc, AcpError) and "live worker limit reached" in str(exc).lower()


class WorkerPool:
    """Tracks live ACP worker sessions and enforces max_live_workers + idle TTL."""

    def __init__(
        self,
        acp: AcpClient,
        *,
        max_live_workers: int = 2,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._acp = acp
        self._max_live_workers = max(1, max_live_workers)
        self._clock = clock
        self._acp_epoch = acp.process_epoch
        self._lock = asyncio.Lock()
        self.loaded_sessions: OrderedDict[str, float] = OrderedDict()

    def set_max_live_workers(self, cap: int) -> None:
        """Update the live worker capacity cap at runtime (e.g. on hosts.toml reload)."""
        self._max_live_workers = max(1, cap)

    def sync_epoch(self) -> None:
        """Clear cached live workers whenever the ACP subprocess restarts."""
        if self._acp.process_epoch != self._acp_epoch:
            self.loaded_sessions.clear()
            self._acp_epoch = self._acp.process_epoch

    def touch(self, session_id: str) -> None:
        """Mark session_id as loaded and most recently used."""
        self.loaded_sessions[session_id] = self._clock()
        self.loaded_sessions.move_to_end(session_id)

    def touch_if_loaded(self, session_id: str) -> None:
        """Refresh LRU timestamp only if session_id is still tracked as live."""
        if session_id in self.loaded_sessions:
            self.touch(session_id)

    def is_loaded(self, session_id: str) -> bool:
        """Return True if session_id currently has a tracked live worker."""
        self.sync_epoch()
        return session_id in self.loaded_sessions

    def hot_session_ids(self) -> frozenset[str]:
        """Snapshot of session IDs currently loaded in RAM."""
        self.sync_epoch()
        return frozenset(self.loaded_sessions.keys())

    async def _evict_unlocked(self, session_id: str, active_ids: set[str], *, reason: str) -> bool:
        if session_id not in self.loaded_sessions or session_id in active_ids:
            return False
        await self._acp.close_session(session_id)
        self.loaded_sessions.pop(session_id, None)
        log.info(
            "acp_worker_evicted",
            session_id=session_id,
            reason=reason,
            live_workers=len(self.loaded_sessions),
        )
        return True

    async def _evict_oldest_idle_unlocked(self, active_ids: set[str], *, reason: str) -> bool:
        for sid in list(self.loaded_sessions):
            if sid not in active_ids:
                return await self._evict_unlocked(sid, active_ids, reason=reason)
        return False

    async def _ensure_slot_unlocked(
        self,
        *,
        active_ids: set[str],
        preferred_evict: str | None = None,
        preferred_bound_elsewhere: bool = False,
        max_workers_override: int | None = None,
        locale: str = "en",
    ) -> None:
        self.sync_epoch()
        cap = (
            max(1, max_workers_override)
            if max_workers_override is not None
            else self._max_live_workers
        )
        if preferred_evict is not None and not preferred_bound_elsewhere:
            await self._evict_unlocked(preferred_evict, active_ids, reason="topic_switch")
        while len(self.loaded_sessions) >= cap:
            if not await self._evict_oldest_idle_unlocked(active_ids, reason="lru"):
                raise RuntimeError(t("guest.busy_slots_err", locale=locale))

    async def _restart_if_stale_idle_unlocked(self, active_ids: set[str]) -> None:
        if active_ids:
            return
        is_stale = getattr(self._acp, "is_binary_stale", None)
        if callable(is_stale) and is_stale():
            await self._acp.restart(reason="binary_updated")
            self.sync_epoch()

    async def acquire_new(
        self,
        *,
        cwd: str,
        extra_dirs: tuple[str, ...],
        model: str | None,
        effort: str | None,
        mode: str,
        active_ids: set[str],
        preferred_evict: str | None = None,
        preferred_bound_elsewhere: bool = False,
        max_workers_override: int | None = None,
        locale: str = "en",
    ) -> AcpSessionInfo:
        """Reserve a worker slot and open a new ACP session (with 1x limit retry)."""
        async with self._lock:
            await self._restart_if_stale_idle_unlocked(active_ids)
            await self._ensure_slot_unlocked(
                active_ids=active_ids,
                preferred_evict=preferred_evict,
                preferred_bound_elsewhere=preferred_bound_elsewhere,
                max_workers_override=max_workers_override,
                locale=locale,
            )
            try:
                info = await self._acp.new_session(
                    cwd=cwd,
                    extra_dirs=extra_dirs,
                    model=model,
                    effort=effort,
                    mode=mode,
                    locale=locale,
                )
            except AcpError as exc:
                if not is_worker_limit_error(exc) or not await self._evict_oldest_idle_unlocked(
                    active_ids, reason="limit_retry"
                ):
                    raise
                info = await self._acp.new_session(
                    cwd=cwd,
                    extra_dirs=extra_dirs,
                    model=model,
                    effort=effort,
                    mode=mode,
                    locale=locale,
                )
            self.sync_epoch()
            self.touch(info.session_id)
            return info

    async def acquire_resume(
        self,
        *,
        session_id: str,
        cwd: str,
        extra_dirs: tuple[str, ...],
        active_ids: set[str],
        preferred_evict: str | None = None,
        preferred_bound_elsewhere: bool = False,
        max_workers_override: int | None = None,
        locale: str = "en",
    ) -> AcpSessionInfo | None:
        """Ensure session_id is loaded via session/resume (with 1x limit retry)."""
        async with self._lock:
            await self._restart_if_stale_idle_unlocked(active_ids)
            self.sync_epoch()
            if (
                preferred_evict is not None
                and preferred_evict != session_id
                and not preferred_bound_elsewhere
            ):
                await self._evict_unlocked(preferred_evict, active_ids, reason="topic_switch")
            if session_id in self.loaded_sessions:
                self.touch(session_id)
                return None
            await self._ensure_slot_unlocked(
                active_ids=active_ids,
                max_workers_override=max_workers_override,
                locale=locale,
            )
            try:
                info = await self._acp.resume_session(
                    session_id=session_id, cwd=cwd, extra_dirs=extra_dirs
                )
            except AcpError as exc:
                if not is_worker_limit_error(exc) or not await self._evict_oldest_idle_unlocked(
                    active_ids, reason="limit_retry"
                ):
                    raise
                info = await self._acp.resume_session(
                    session_id=session_id, cwd=cwd, extra_dirs=extra_dirs
                )
            self.sync_epoch()
            self.touch(session_id)
            return info

    async def close(self, session_id: str) -> None:
        """Explicitly close an ACP worker and remove it from the pool."""
        async with self._lock:
            self.sync_epoch()
            await self._acp.close_session(session_id)
            self.loaded_sessions.pop(session_id, None)

    async def evict(self, session_id: str, *, active_ids: set[str], reason: str = "manual") -> bool:
        """Evict a single idle worker if tracked and not running an active turn."""
        async with self._lock:
            self.sync_epoch()
            return await self._evict_unlocked(session_id, active_ids, reason=reason)

    async def evict_oldest_idle(self, *, active_ids: set[str], reason: str = "shared") -> bool:
        """Evict the least-recently-used non-active worker in this pool."""
        async with self._lock:
            self.sync_epoch()
            return await self._evict_oldest_idle_unlocked(active_ids, reason=reason)

    async def reap_idle(self, *, active_ids: set[str], idle_ttl_sec: int) -> int:
        """Close all non-active workers idle for at least idle_ttl_sec seconds."""
        if idle_ttl_sec <= 0:
            return 0
        async with self._lock:
            self.sync_epoch()
            now = self._clock()
            evicted = 0
            for sid, last_used in list(self.loaded_sessions.items()):
                if sid in active_ids:
                    continue
                if now - last_used >= idle_ttl_sec and await self._evict_unlocked(
                    sid, active_ids, reason="idle_ttl"
                ):
                    evicted += 1
            return evicted
