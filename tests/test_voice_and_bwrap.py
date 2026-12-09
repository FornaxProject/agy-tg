"""Unit tests for local voice STT and per-guest bwrap namespace switching."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import SecretStr

from agy_tg.acp_types import AcpSessionInfo, ModelChoice
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.slot_scheduler import SlotScheduler
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.voice import VoiceTranscriber, extract_voice_payload
from agy_tg.worker_pool import WorkerPool


class _FakeTg:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._mid = 600

    async def call_method(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        self.calls.append((method, dict(payload or {})))
        if method == "sendMessage":
            self._mid += 1
            return {"message_id": self._mid}
        return True


class _FakeAcp:
    def __init__(self) -> None:
        self.available_models = [ModelChoice("gemini-4-neon", "Gemini 4 Neon")]
        self.available_efforts = ["low", "high"]
        self.process_epoch = 1
        self.is_running = True
        self.stopped = 0
        self.extra_env: dict[str, str] = {}
        self._seq = 0

    def set_extra_env(self, extra: dict[str, str]) -> None:
        self.extra_env = dict(extra)

    async def stop(self) -> None:
        self.stopped += 1
        self.is_running = False
        self.process_epoch += 1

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
        _ = locale
        self.is_running = True
        self._seq += 1
        return AcpSessionInfo(
            session_id=f"sid-{self._seq}",
            current_model=model or "gemini-4-neon",
            current_effort=effort or "high",
            models=self.available_models,
            efforts=self.available_efforts,
        )

    async def close_session(self, session_id: str) -> None:
        pass


@pytest.mark.asyncio
async def test_voice_transcriber_and_handle_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Seg:
        def __init__(self, text: str) -> None:
            self.text = text

    class _FakeWhisper:
        def transcribe(
            self, audio: str, *, language: str | None = None, vad_filter: bool = True
        ) -> tuple[list[_Seg], None]:
            return ([_Seg("Проверь статус"), _Seg("пожалуйста")], None)

    vt = VoiceTranscriber(
        model_name="base", idle_unload_sec=60, model_factory=lambda _n: _FakeWhisper()
    )
    assert vt.is_available() and not vt.is_loaded
    assert extract_voice_payload(
        {"voice": {"file_id": "abc", "file_size": 123, "mime_type": "audio/ogg"}}
    ) == ("abc", 123, ".ogg")

    cfg = Settings(
        bot_token=SecretStr("123:TEST"),
        owner_id=100,
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
    )
    tg = _FakeTg()
    acp = _FakeAcp()
    store = SessionStore(cfg.db_path)
    policy = AccessPolicy(allowed_user_ids=frozenset({100}), admin_user_ids=frozenset({100}))
    ctrl = BridgeController(
        settings=cfg,
        client=cast(Any, tg),
        acp=cast(Any, acp),
        store=store,
        policy=policy,
        voice=vt,
    )
    ctrl.store.upsert(
        chat_id=100,
        thread_id=0,
        session_id="s1",
        cwd=str(tmp_path),
        extra_dirs=(),
        model="gemini-4-neon",
        effort="high",
        mode="chat",
        user_id=100,
    )

    async def _fake_dl(*_a: Any, **_kw: Any) -> bytes:
        return b"OggS-fake"

    monkeypatch.setattr("agy_tg.voice.download_telegram_file_bytes", _fake_dl)
    submitted: list[str] = []

    async def _fake_submit(
        chat_id: int, thread_id: int, text: str, photos: list[Any], **kw: Any
    ) -> None:
        submitted.append(text)

    monkeypatch.setattr(ctrl, "submit_prompt", _fake_submit)
    await ctrl.handle_update(
        {
            "message": {
                "from": {"id": 100},
                "chat": {"id": 100, "type": "private"},
                "voice": {"file_id": "v1", "file_size": 10},
            }
        }
    )
    if ctrl._bg_tasks:
        await asyncio.gather(*list(ctrl._bg_tasks))
    assert submitted == ["Проверь статус пожалуйста"]
    assert vt.is_loaded
    assert vt.maybe_unload_idle(now=vt._last_used + 120.0) is True
    assert not vt.is_loaded


@pytest.mark.asyncio
async def test_slot_scheduler_switches_guest_bwrap_namespace() -> None:
    admin_acp = _FakeAcp()
    guest_acp = _FakeAcp()
    admin_pool = WorkerPool(cast(Any, admin_acp), max_live_workers=2)
    guest_pool = WorkerPool(cast(Any, guest_acp), max_live_workers=1)
    sched = SlotScheduler(
        admin_pool=admin_pool,
        guest_acp=cast(Any, guest_acp),
        guest_pool=guest_pool,
        max_total_workers=2,
    )
    async with sched.guest_turn_slot(111, active_ids_fn=set) as gpool:
        await gpool.acquire_new(
            cwd="/tmp", extra_dirs=(), model="m", effort="low", mode="guest", active_ids=set()
        )
        assert guest_acp.extra_env == {"AGY_GUEST_UID": "111"}
        assert guest_acp.stopped == 0
    async with sched.guest_turn_slot(111, active_ids_fn=set):
        assert guest_acp.stopped == 0
    async with sched.guest_turn_slot(222, active_ids_fn=set):
        assert guest_acp.stopped == 1
        assert guest_acp.extra_env == {"AGY_GUEST_UID": "222"}
