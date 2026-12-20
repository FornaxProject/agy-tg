"""Task lifecycle tracking, worker reaping, host project caches, and bounded state containers."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from agy_tg.artifacts import CB_ART
from agy_tg.host_registry import ReloadReport
from agy_tg.host_types import LOCAL_HOST_ID

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

log = structlog.get_logger(__name__)


class _BoundedDict[K, V](dict[K, V]):
    """LRU-ordered dict with a fixed ceiling to bound abandoned UI state in RAM."""

    def __init__(self, maxlen: int = 64) -> None:
        super().__init__()
        self._maxlen = max(1, maxlen)

    def __setitem__(self, key: K, value: V) -> None:
        if key in self:
            super().__delitem__(key)
        super().__setitem__(key, value)
        while len(self) > self._maxlen:
            self.pop(next(iter(self)), None)


def register_active_turn_task(
    ctrl: BridgeController,
    key: tuple[int, int],
    task: asyncio.Task[None],
    *,
    session_id: str = "",
    host_id: str = LOCAL_HOST_ID,
) -> None:
    """Track an active turn task and automatically clean up state upon completion."""
    tkey = (key[0], key[1], session_id)
    ctrl._active_turns[tkey] = task
    ctrl._active_turn_hosts[tkey] = host_id
    if session_id:
        ctrl._active_turn_sessions[tkey] = session_id

    def _cleanup(done: asyncio.Task[None]) -> None:
        if not done.cancelled() and (exc := done.exception()) is not None:
            log.warning("active_turn_unhandled_error", error=type(exc).__name__)
        if ctrl._active_turns.get(tkey) is task:
            ctrl._active_turns.pop(tkey, None)
            ctrl._active_turn_sessions.pop(tkey, None)
            ctrl._active_turn_hosts.pop(tkey, None)
        ctrl.scheduler.notify_turn_finished()

    task.add_done_callback(_cleanup)


def spawn_bg_task(ctrl: BridgeController, coro: Any) -> asyncio.Task[None]:
    """Track a background coroutine and consume any unhandled exception."""
    task: asyncio.Task[None] = asyncio.create_task(coro)
    ctrl._bg_tasks.add(task)

    def _done(t_done: asyncio.Task[None]) -> None:
        ctrl._bg_tasks.discard(t_done)
        if not t_done.cancelled() and (exc := t_done.exception()) is not None:
            log.warning("bg_task_unhandled_error", error=type(exc).__name__)

    task.add_done_callback(_done)
    return task


async def shutdown_controller(ctrl: BridgeController) -> None:
    """Cancel and await all active turns, background tasks, and pending OAuth logins."""
    await ctrl._media_groups.close()
    pending: list[asyncio.Task[None]] = [
        t_item for t_item in (*ctrl._active_turns.values(), *ctrl._bg_tasks) if not t_item.done()
    ]
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    await ctrl.oauth.close_all()


def active_session_ids(ctrl: BridgeController, *, host_id: str | None = None) -> set[str]:
    """Return session IDs currently running a live turn (optionally scoped to `host_id`)."""
    active: set[str] = set()
    for tkey, task in ctrl._active_turns.items():
        if task.done():
            continue
        if host_id is not None and ctrl._active_turn_hosts.get(tkey, LOCAL_HOST_ID) != host_id:
            continue
        if tkey[2]:
            active.add(tkey[2])
        elif (sid := ctrl._active_turn_sessions.get(tkey)) is not None:
            active.add(sid)
        elif (rec := ctrl.store.get(tkey[0], tkey[1])) is not None:
            active.add(rec.session_id)
    return active


def active_turn_count(ctrl: BridgeController, host_id: str) -> int:
    """Return count of currently running turns on `host_id`."""
    return sum(
        1
        for tkey, task in ctrl._active_turns.items()
        if not task.done() and ctrl._active_turn_hosts.get(tkey, LOCAL_HOST_ID) == host_id
    )


def find_active_turn_key(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    *,
    session_id: str | None = None,
) -> tuple[int, int, str] | None:
    """Resolve the active turn key for `(chat_id, thread_id)` and optional `session_id`."""
    if session_id is not None:
        cand = (chat_id, thread_id, session_id)
        task = ctrl._active_turns.get(cand)
        return cand if task is not None and not task.done() else None
    rec = ctrl.store.get(chat_id, thread_id)
    candidates: list[tuple[int, int, str]] = []
    if rec is not None:
        candidates.append((chat_id, thread_id, rec.session_id))
    candidates.append((chat_id, thread_id, ""))
    for cand in candidates:
        task = ctrl._active_turns.get(cand)
        if task is not None and not task.done():
            return cand
    return None


async def reload_hosts(ctrl: BridgeController) -> ReloadReport:
    """Hot-reload `hosts.toml` without disrupting hosts with active turns."""
    active_hosts = {
        hid
        for tkey, hid in ctrl._active_turn_hosts.items()
        if (task := ctrl._active_turns.get(tkey)) is not None and not task.done()
    }
    return await ctrl.hosts.reload_from_settings(ctrl.cfg, active_turn_hosts=active_hosts)


async def reap_idle_workers(ctrl: BridgeController) -> int:
    """Evict idle ACP workers, shut down idle guest ACP, expire OAuth, and unload idle voice."""
    evicted = 0
    for backend in ctrl.hosts.all_hosts():
        host_active = active_session_ids(ctrl, host_id=backend.host_id)
        evicted += await backend.pool.reap_idle(
            active_ids=host_active, idle_ttl_sec=ctrl.cfg.worker_idle_ttl_sec
        )
    local_active = active_session_ids(ctrl, host_id=LOCAL_HOST_ID)
    if ctrl.guest_pool is not None:
        evicted += await ctrl.guest_pool.reap_idle(
            active_ids=local_active, idle_ttl_sec=ctrl.cfg.worker_idle_ttl_sec
        )
    await ctrl.scheduler.maybe_shutdown_idle_guest(active_ids=local_active)
    await ctrl.oauth.cleanup_expired()
    ctrl.voice.maybe_unload_idle()
    return evicted


async def refresh_projects_for_host(ctrl: BridgeController, host_id: str) -> tuple[list[str], bool]:
    """Fetch project list for `host_id`; fall back to cached list if remote host is offline."""
    backend = ctrl.hosts.require(host_id)
    try:
        projects = await backend.transport.list_projects()
    except Exception as exc:
        backend.mark_offline(str(exc))
        return (list(backend.project_cache), False)
    backend.project_cache = list(projects)
    backend.mark_online()
    if backend.is_local:
        ctrl.project_index = list(projects)
    return (projects, True)


def register_original_batch(
    ctrl: BridgeController,
    paths: Sequence[Path | str],
    *,
    user_id: int = 0,
    host_id: str = LOCAL_HOST_ID,
) -> str:
    """Register up to 30 recent photo-original download batches and return callback data."""
    ctrl._batch_seq += 1
    key = str(ctrl._batch_seq)
    ctrl.original_batches[key] = (user_id, host_id, [str(p) for p in paths])
    while len(ctrl.original_batches) > 30:
        ctrl.original_batches.pop(next(iter(ctrl.original_batches)), None)
    return CB_ART.encode("orig", key)


def get_original_batch_meta(
    ctrl: BridgeController, key: str, *, user_id: int | None = None
) -> tuple[str, list[str]] | None:
    """Return `(host_id, paths)` for a photo-original batch if authorized for `user_id`."""
    if (entry := ctrl.original_batches.get(key)) is None:
        return None
    owner_uid, host_id, paths = entry
    if user_id is not None and not ctrl.auth.is_owner(user_id) and owner_uid != user_id:
        return None
    return (host_id, paths)
