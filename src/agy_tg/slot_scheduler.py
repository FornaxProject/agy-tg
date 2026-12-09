"""Priority slot scheduler coordinating admin_acp and lazy guest_acp within a 2-worker budget."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress

import structlog

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import AcpSessionInfo
from agy_tg.i18n import t
from agy_tg.worker_pool import WorkerPool

log = structlog.get_logger(__name__)


class SlotScheduler:
    """Enforces owner priority (1 guaranteed slot, up to 2) and FIFO-serialized guest slot."""

    def __init__(
        self,
        *,
        admin_pool: WorkerPool,
        guest_acp: AcpClient | None = None,
        guest_pool: WorkerPool | None = None,
        max_total_workers: int = 2,
        guest_idle_shutdown_sec: int = 1200,
        max_guest_queue: int = 5,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.admin_pool = admin_pool
        self.guest_acp = guest_acp
        self.guest_pool = guest_pool
        self._max_total = max(1, max_total_workers)
        self._guest_idle_shutdown_sec = max(0, guest_idle_shutdown_sec)
        self._max_guest_queue = max(1, max_guest_queue)
        self._clock = clock
        self._budget_lock = asyncio.Lock()
        self._guest_lock = asyncio.Lock()
        self._guest_queue: list[int] = []
        self._slot_freed = asyncio.Event()
        self._last_guest_ts: float = 0.0
        self._active_guest_uid: int | None = None
        self._running_guest_uid: int | None = None

    @property
    def guest_enabled(self) -> bool:
        return self.guest_acp is not None and self.guest_pool is not None

    def reset_active_guest(self) -> None:
        """Clear cached guest bwrap namespace owner (e.g. after manual guest_acp stop)."""
        self._active_guest_uid = None

    async def close_guest_session(self, session_id: str, *, owner_uid: int | None = None) -> None:
        """Close a guest session under _guest_lock without racing another guest's namespace."""
        if not self.guest_enabled or self.guest_pool is None:
            return
        async with self._guest_lock:
            if owner_uid is not None and self._active_guest_uid not in (None, owner_uid):
                self.guest_pool.loaded_sessions.pop(session_id, None)
                return
            await self.guest_pool.close(session_id)

    async def set_guest_model(
        self,
        session_id: str,
        model: str,
        *,
        effort: str | None = None,
        owner_uid: int | None = None,
    ) -> None:
        """Update model/effort on a loaded guest session under _guest_lock."""
        if not self.guest_enabled or self.guest_acp is None or self.guest_pool is None:
            return
        async with self._guest_lock:
            if owner_uid is not None and self._active_guest_uid not in (None, owner_uid):
                return
            if self.guest_pool.is_loaded(session_id):
                await self.guest_acp.set_model(session_id, model, effort=effort)

    def notify_turn_finished(self) -> None:
        """Wake any queued guest waiting on a busy admin slot."""
        self._slot_freed.set()

    def _live_guest_count(self) -> int:
        if self.guest_pool is None:
            return 0
        self.guest_pool.sync_epoch()
        return len(self.guest_pool.loaded_sessions)

    def _live_admin_count(self) -> int:
        self.admin_pool.sync_epoch()
        return len(self.admin_pool.loaded_sessions)

    async def _make_room_for_admin(
        self,
        *,
        active_ids: set[str],
        preferred_evict: str | None,
        preferred_bound_elsewhere: bool,
    ) -> int:
        async with self._budget_lock:
            will_self_evict = (
                preferred_evict is not None
                and not preferred_bound_elsewhere
                and preferred_evict in self.admin_pool.loaded_sessions
                and preferred_evict not in active_ids
            )
            effective_admin = self._live_admin_count() - (1 if will_self_evict else 0)
            if (
                self.guest_pool is not None
                and effective_admin + self._live_guest_count() >= self._max_total
            ):
                await self.guest_pool.evict_oldest_idle(
                    active_ids=active_ids, reason="admin_priority"
                )
            return max(1, self._max_total - self._live_guest_count())

    async def acquire_admin_new(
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
        locale: str = "en",
    ) -> AcpSessionInfo:
        cap = await self._make_room_for_admin(
            active_ids=active_ids,
            preferred_evict=preferred_evict,
            preferred_bound_elsewhere=preferred_bound_elsewhere,
        )
        return await self.admin_pool.acquire_new(
            cwd=cwd,
            extra_dirs=extra_dirs,
            model=model,
            effort=effort,
            mode=mode,
            active_ids=active_ids,
            preferred_evict=preferred_evict,
            preferred_bound_elsewhere=preferred_bound_elsewhere,
            max_workers_override=cap,
            locale=locale,
        )

    async def acquire_admin_resume(
        self,
        *,
        session_id: str,
        cwd: str,
        extra_dirs: tuple[str, ...],
        active_ids: set[str],
        preferred_evict: str | None = None,
        preferred_bound_elsewhere: bool = False,
        locale: str = "en",
    ) -> AcpSessionInfo | None:
        if self.admin_pool.is_loaded(session_id):
            return await self.admin_pool.acquire_resume(
                session_id=session_id,
                cwd=cwd,
                extra_dirs=extra_dirs,
                active_ids=active_ids,
                preferred_evict=preferred_evict,
                preferred_bound_elsewhere=preferred_bound_elsewhere,
                locale=locale,
            )
        cap = await self._make_room_for_admin(
            active_ids=active_ids,
            preferred_evict=preferred_evict,
            preferred_bound_elsewhere=preferred_bound_elsewhere,
        )
        return await self.admin_pool.acquire_resume(
            session_id=session_id,
            cwd=cwd,
            extra_dirs=extra_dirs,
            active_ids=active_ids,
            preferred_evict=preferred_evict,
            preferred_bound_elsewhere=preferred_bound_elsewhere,
            max_workers_override=cap,
            locale=locale,
        )

    @asynccontextmanager
    async def guest_turn_slot(
        self,
        user_id: int,
        *,
        active_ids_fn: Callable[[], set[str]],
        on_queued: Callable[[int], Awaitable[None]] | None = None,
        target_session_id: str | None = None,
        locale: str = "en",
    ) -> AsyncIterator[WorkerPool]:
        """Serialize guest turns via FIFO queue and claim the shared guest worker slot."""
        if not self.guest_enabled or self.guest_pool is None:
            raise RuntimeError(t("guest.disabled_err", locale=locale))
        if user_id in self._guest_queue or self._running_guest_uid == user_id:
            raise RuntimeError(t("guest.dup_queue_err", locale=locale))
        if len(self._guest_queue) >= self._max_guest_queue:
            raise RuntimeError(t("guest.queue_full_err", locale=locale))
        self._guest_queue.append(user_id)
        notified = False
        try:
            if self._guest_lock.locked() and on_queued is not None:
                await on_queued(len(self._guest_queue))
                notified = True
            async with self._guest_lock:
                if user_id in self._guest_queue:
                    self._guest_queue.remove(user_id)
                self._running_guest_uid = user_id
                try:
                    while True:
                        async with self._budget_lock:
                            total = self._live_admin_count() + self._live_guest_count()
                            reusing_own = (
                                target_session_id is not None
                                and self._active_guest_uid == user_id
                                and self.guest_pool.is_loaded(target_session_id)
                            )
                            if total < self._max_total or (
                                reusing_own and total == self._max_total
                            ):
                                break
                            active = active_ids_fn()
                            if not reusing_own and await self.guest_pool.evict_oldest_idle(
                                active_ids=active, reason="guest_fifo"
                            ):
                                continue
                            if self._live_admin_count() > 1 and (
                                await self.admin_pool.evict_oldest_idle(
                                    active_ids=active, reason="guest_share"
                                )
                            ):
                                continue
                        if not notified and on_queued is not None:
                            await on_queued(1)
                            notified = True
                        self._slot_freed.clear()
                        with suppress(TimeoutError):
                            await asyncio.wait_for(self._slot_freed.wait(), timeout=0.5)
                    if self.guest_acp is not None:
                        if (
                            self._active_guest_uid is not None
                            and self._active_guest_uid != user_id
                            and self.guest_acp.is_running
                        ):
                            for sid in list(self.guest_pool.loaded_sessions):
                                await self.guest_pool.close(sid)
                            await self.guest_acp.stop()
                            self.guest_pool.sync_epoch()
                            log.info(
                                "guest_acp_switched_namespace",
                                prev_uid=self._active_guest_uid,
                                next_uid=user_id,
                            )
                        if hasattr(self.guest_acp, "set_extra_env"):
                            self.guest_acp.set_extra_env({"AGY_GUEST_UID": str(user_id)})
                        self._active_guest_uid = user_id
                    self._last_guest_ts = self._clock()
                    yield self.guest_pool
                finally:
                    self._running_guest_uid = None
        finally:
            self._last_guest_ts = self._clock()
            if user_id in self._guest_queue:
                self._guest_queue.remove(user_id)
            self.notify_turn_finished()

    async def maybe_shutdown_idle_guest(self, *, active_ids: set[str]) -> bool:
        """Stop lazy guest_acp process back to 0 MB RAM after guest_idle_shutdown_sec."""
        if not self.guest_enabled or self.guest_acp is None or self.guest_pool is None:
            return False
        if not self.guest_acp.is_running or self._guest_lock.locked() or self._guest_queue:
            return False
        if any(sid in active_ids for sid in self.guest_pool.loaded_sessions):
            return False
        if self._guest_idle_shutdown_sec <= 0 or self._last_guest_ts <= 0.0:
            return False
        if self._clock() - self._last_guest_ts < self._guest_idle_shutdown_sec:
            return False
        for sid in list(self.guest_pool.loaded_sessions):
            await self.guest_pool.close(sid)
        await self.guest_acp.stop()
        self._active_guest_uid = None
        log.info("guest_acp_idle_stopped")
        return True
