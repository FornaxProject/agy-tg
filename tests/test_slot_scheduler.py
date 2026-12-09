"""Stage 2 scheduler tests: admin priority, FIFO guest queue, lazy shutdown, fail-closed."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import AcpSessionInfo, ModelChoice, PromptResult
from agy_tg.auth import AuthManager
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.slot_scheduler import SlotScheduler
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.user_store import UserStore
from agy_tg.worker_pool import WorkerPool


class _TrackAcp(AcpClient):
    """Fake ACP client tracking live sessions, running state, and stop count."""

    def __init__(self, prefix: str) -> None:
        super().__init__("agy")
        self.process_epoch = 1
        self._prefix = prefix
        self._running = False
        self.live: set[str] = set()
        self.closed: list[str] = []
        self.stopped_count = 0
        self._seq = 0
        self.available_models = [ModelChoice("gemini-4-carbon", "Gemini 4 Carbon")]

    @property
    def is_running(self) -> bool:
        return self._running

    async def stop(self) -> None:
        self._running = False
        self.stopped_count += 1

    async def new_session(
        self,
        *,
        cwd: str,
        extra_dirs: tuple[str, ...] = (),
        model: str | None = None,
        effort: str | None = None,
        mode: str = "project",
        locale: str = "en",
    ) -> AcpSessionInfo:
        _ = (cwd, extra_dirs, mode, locale)
        self._running = True
        self._seq += 1
        sid = f"{self._prefix}-{self._seq}"
        self.live.add(sid)
        return AcpSessionInfo(sid, model or "gemini-4-carbon", effort or "low")

    async def close_session(self, session_id: str) -> None:
        self.live.discard(session_id)
        self.closed.append(session_id)

    async def prompt(
        self, session_id: str, blocks: list[dict[str, Any]], *, timeout: float = 1800.0
    ) -> PromptResult:
        _ = (session_id, blocks, timeout)
        return PromptResult(stop_reason="end_turn", total_tokens=20)


@pytest.mark.asyncio
async def test_slot_scheduler_admin_priority_fifo_queue_and_lazy_shutdown(tmp_path: Path) -> None:
    admin_acp, guest_acp = _TrackAcp("adm"), _TrackAcp("gst")
    now = [1000.0]
    admin_pool = WorkerPool(admin_acp, max_live_workers=2, clock=lambda: now[0])
    guest_pool = WorkerPool(guest_acp, max_live_workers=1, clock=lambda: now[0])
    sched = SlotScheduler(
        admin_pool=admin_pool,
        guest_acp=guest_acp,
        guest_pool=guest_pool,
        max_total_workers=2,
        guest_idle_shutdown_sec=60,
        clock=lambda: now[0],
    )
    assert not guest_acp.is_running

    # Admin takes 2 idle slots -> Guest A preempts 1 idle admin slot (admin keeps 1).
    a1 = await sched.acquire_admin_new(
        cwd=str(tmp_path), extra_dirs=(), model=None, effort=None, mode="project", active_ids=set()
    )
    a2 = await sched.acquire_admin_new(
        cwd=str(tmp_path), extra_dirs=(), model=None, effort=None, mode="project", active_ids=set()
    )
    assert admin_acp.live == {a1.session_id, a2.session_id}

    queued_positions: list[int] = []
    g1_started, g1_release = asyncio.Event(), asyncio.Event()
    order: list[str] = []

    async def _run_guest(uid: int, hold: bool) -> None:
        async def _on_q(pos: int) -> None:
            queued_positions.append(pos)

        async with sched.guest_turn_slot(uid, active_ids_fn=lambda: set(), on_queued=_on_q) as gp:
            info = await gp.acquire_new(
                cwd=str(tmp_path),
                extra_dirs=(),
                model=None,
                effort=None,
                mode="chat",
                active_ids=set(),
            )
            order.append(f"start-{uid}")
            if hold:
                g1_started.set()
                await g1_release.wait()
            order.append(f"end-{uid}-{info.session_id}")

    t_a = asyncio.create_task(_run_guest(200, hold=True))
    await g1_started.wait()
    assert admin_acp.live == {a2.session_id} and len(guest_acp.live) == 1

    # Guest B queues behind Guest A (FIFO) -> receives queue position #1.
    t_b = asyncio.create_task(_run_guest(300, hold=False))
    await asyncio.sleep(0.02)
    assert queued_positions == [1]
    g1_release.set()
    await asyncio.gather(t_a, t_b)
    assert order[0] == "start-200" and order[2] == "start-300"

    # Admin opens 2nd slot while guest is idle -> immediately preempts idle guest worker.
    await sched.acquire_admin_new(
        cwd=str(tmp_path), extra_dirs=(), model=None, effort=None, mode="project", active_ids=set()
    )
    assert len(guest_acp.live) == 0 and len(admin_acp.live) == 2

    # After guest_idle_shutdown_sec, lazy guest_acp stops to 0 MB RAM
    # (1 stop on 200->300 namespace switch + 1 stop on idle shutdown).
    now[0] = 1070.0
    assert await sched.maybe_shutdown_idle_guest(active_ids=set())
    assert not guest_acp.is_running and guest_acp.stopped_count == 2


@pytest.mark.asyncio
async def test_guest_fail_closed_when_guest_acp_disabled(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((method, payload))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=100,
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
        guest_enabled=False,
    )
    admin_acp = _TrackAcp("adm")
    store = SessionStore(cfg.db_path)
    auth = AuthManager(settings=cfg, store=store, user_store=UserStore(store.conn))
    policy = AccessPolicy(allowed_user_ids=frozenset(), admin_user_ids=frozenset())
    try:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http,
            TelegramClient(cfg.bot_token, http_client=http) as tg,
        ):
            ctrl = BridgeController(
                settings=cfg, client=tg, acp=admin_acp, store=store, policy=policy, auth=auth
            )
            ctrl.user_store.upsert_user(user_id=200, role="guest")
            await ctrl.handle_update(
                {
                    "message": {
                        "from": {"id": 200},
                        "chat": {"id": 200, "type": "private"},
                        "text": "hello",
                    }
                }
            )
            assert admin_acp.live == set()
            assert "Guest contour is disabled" in calls[-1][1]["text"]
    finally:
        store.close()
