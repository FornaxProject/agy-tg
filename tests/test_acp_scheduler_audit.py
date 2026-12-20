"""Concurrency and lifecycle regression tests for H-03, H-04, and H-05."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import AcpSessionInfo
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.slot_scheduler import SlotScheduler
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.voice import VoiceTranscriber
from agy_tg.worker_pool import WorkerPool


class _MiniAcp(AcpClient):
    def __init__(self) -> None:
        super().__init__("agy")
        self.process_epoch = 1
        self._alive = False
        self.started_calls = 0
        self.closed: list[str] = []
        self.locales: list[str] = []
        self._seq = 0

    @property
    def is_running(self) -> bool:
        return self._alive

    async def start(self) -> None:
        self.started_calls += 1
        self._alive = True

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
        _ = (cwd, extra_dirs, model, effort, mode)
        self._alive = True
        self.locales.append(locale)
        self._seq += 1
        return AcpSessionInfo(f"s-{self._seq}", "m", "low")

    async def close_session(self, session_id: str) -> None:
        if not self.is_running:
            return
        self.closed.append(session_id)


@pytest.mark.asyncio
async def test_slot_scheduler_reuses_same_guest_worker_and_acp_close_noop(tmp_path: Path) -> None:
    admin_acp, guest_acp = _MiniAcp(), _MiniAcp()
    admin_pool = WorkerPool(admin_acp, max_live_workers=2)
    guest_pool = WorkerPool(guest_acp, max_live_workers=1)
    sched = SlotScheduler(
        admin_pool=admin_pool, guest_acp=guest_acp, guest_pool=guest_pool, max_total_workers=2
    )
    # Stopped real AcpClient.close_session must NOT spawn subprocess
    real_acp = AcpClient("/nonexistent/agy")
    await real_acp.close_session("ghost")
    assert not real_acp.is_running

    await sched.acquire_admin_new(
        cwd=str(tmp_path),
        extra_dirs=(),
        model=None,
        effort=None,
        mode="chat",
        active_ids=set(),
        locale="ru",
    )
    assert admin_acp.locales == ["ru"]
    async with sched.guest_turn_slot(200, active_ids_fn=lambda: set()) as gp:
        info = await gp.acquire_new(
            cwd=str(tmp_path),
            extra_dirs=(),
            model=None,
            effort=None,
            mode="guest",
            active_ids=set(),
        )
    async with sched.guest_turn_slot(
        200, active_ids_fn=lambda: set(), target_session_id=info.session_id
    ) as gp:
        assert gp.is_loaded(info.session_id)
    assert guest_acp.closed == []


@pytest.mark.asyncio
async def test_voice_handler_does_not_block_polling_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def _slow_transcribe(*_a: Any, **_kw: Any) -> str:
        started.set()
        await release.wait()
        return "hello"

    monkeypatch.setattr("agy_tg.message_pipeline.transcribe_telegram_voice", _slow_transcribe)
    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=100,
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
    )
    store = SessionStore(cfg.db_path)
    try:
        async with (
            httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"ok": True}))
            ) as http,
            TelegramClient(cfg.bot_token, http_client=http) as tg,
        ):
            ctrl = BridgeController(
                settings=cfg,
                client=tg,
                acp=_MiniAcp(),
                store=store,
                policy=AccessPolicy(frozenset({100}), frozenset({100})),
                voice=VoiceTranscriber(model_factory=lambda _n: cast(Any, object())),
            )
            await asyncio.wait_for(
                ctrl.handle_update(
                    {
                        "message": {
                            "from": {"id": 100},
                            "chat": {"id": 100, "type": "private"},
                            "voice": {"file_id": "v1", "file_size": 10},
                        }
                    }
                ),
                timeout=0.5,
            )
            await asyncio.wait_for(started.wait(), timeout=0.5)
            release.set()
            await ctrl.shutdown()
    finally:
        store.close()
