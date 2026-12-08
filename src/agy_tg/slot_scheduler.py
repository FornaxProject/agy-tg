"""Priority slot scheduler coordinating admin_acp and lazy guest_acp within a 2-worker budget."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress

import structlog

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import AcpSessionInfo
from agy_tg.worker_pool import WorkerPool

log = structlog.get_logger(__name__)

_GUEST_DISABLED_MSG = "Гостевой контур отключён администратором (AGY_TG_GUEST_ENABLED=false)."
_GUEST_DUP_QUEUE_MSG = "Ваш предыдущий запрос ещё в очереди. Дождитесь завершения."
_GUEST_QUEUE_FULL_MSG = "Очередь гостей заполнена. Попробуйте через пару минут."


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
        self._guest_lock = asyncio.Lock()
        self._guest_queue: list[int] = []
        self._slot_freed = asyncio.Event()
        self._last_guest_ts: float = 0.0
        self._active_guest_uid: int | None = None

    @property
    def guest_enabled(self) -> bool:
        return self.guest_acp is not None and self.guest_pool is not None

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
            await self.guest_pool.evict_oldest_idle(active_ids=active_ids, reason="admin_priority")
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
    ) -> AcpSessionInfo | None:
        if self.admin_pool.is_loaded(session_id):
            return await self.admin_pool.acquire_resume(
                session_id=session_id,
                cwd=cwd,
                extra_dirs=extra_dirs,
                active_ids=active_ids,
                preferred_evict=preferred_evict,
                preferred_bound_elsewhere=preferred_bound_elsewhere,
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
        )

    @asynccontextmanager
    async def guest_turn_slot(
        self,
        user_id: int,
        *,
        active_ids_fn: Callable[[], set[str]],
        on_queued: Callable[[int], Awaitable[None]] | None = None,
    ) -> AsyncIterator[WorkerPool]:
        """Serialize guest turns via FIFO queue and claim the shared guest worker slot."""
        if not self.guest_enabled or self.guest_pool is None:
            raise RuntimeError(_GUEST_DISABLED_MSG)
        if user_id in self._guest_queue:
            raise RuntimeError(_GUEST_DUP_QUEUE_MSG)
        if len(self._guest_queue) >= self._max_guest_queue:
            raise RuntimeError(_GUEST_QUEUE_FULL_MSG)
        self._guest_queue.append(user_id)
        notified = False
        try:
            if self._guest_lock.locked() and on_queued is not None:
                await on_queued(len(self._guest_queue))
                notified = True
            async with self._guest_lock:
                while self._live_admin_count() + self._live_guest_count() >= self._max_total:
                    active = active_ids_fn()
                    if await self.guest_pool.evict_oldest_idle(
                        active_ids=active, reason="guest_fifo"
                    ):
                        continue
                    if self._live_admin_count() > 1 and await self.admin_pool.evict_oldest_idle(
                        active_ids=active, reason="guest_share"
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
