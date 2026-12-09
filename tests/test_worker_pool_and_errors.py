"""Regression tests for ACP worker pool eviction, idle GC, callback errors, and logging."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import AcpError, AcpSessionInfo, ModelChoice, PromptResult
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.worker_pool import WorkerPool


class _LimitedAcp(AcpClient):
    """Fake ACP client enforcing a strict max_workers cap like `agy acp --process-per-session`."""

    def __init__(self, *, max_workers: int = 2, fail_new: Exception | None = None) -> None:
        super().__init__("agy")
        self.process_epoch = 1
        self.max_workers = max_workers
        self.fail_new = fail_new
        self.live: set[str] = set()
        self.closed: list[str] = []
        self.resumed: list[str] = []
        self.gates: dict[str, asyncio.Event] = {}
        self.started: dict[str, asyncio.Event] = {}
        self._seq = 0
        self.available_models = [ModelChoice(id="gemini-4-neon", name="Gemini 4 Neon")]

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
        if self.fail_new is not None:
            raise self.fail_new
        if len(self.live) >= self.max_workers:
            raise AcpError("ACP session/new error: live worker limit reached")
        self._seq += 1
        sid = f"sid-{self._seq:02d}"
        self.live.add(sid)
        return AcpSessionInfo(
            session_id=sid,
            current_model=model or "gemini-4-neon",
            current_effort=effort or "high",
            models=list(self.available_models),
        )

    async def resume_session(
        self, *, session_id: str, cwd: str, extra_dirs: tuple[str, ...] = ()
    ) -> AcpSessionInfo:
        _ = (cwd, extra_dirs)
        if session_id not in self.live and len(self.live) >= self.max_workers:
            raise AcpError("ACP session/resume error: live worker limit reached")
        self.live.add(session_id)
        self.resumed.append(session_id)
        return AcpSessionInfo(
            session_id=session_id, current_model="gemini-4-neon", current_effort="high"
        )

    async def close_session(self, session_id: str) -> None:
        self.live.discard(session_id)
        self.closed.append(session_id)

    async def prompt(
        self, session_id: str, blocks: list[dict[str, Any]], *, timeout: float = 1800.0
    ) -> PromptResult:
        _ = (blocks, timeout)
        if (ev := self.started.get(session_id)) is not None:
            ev.set()
        if (gate := self.gates.get(session_id)) is not None:
            await gate.wait()
        return PromptResult(stop_reason="end_turn", total_tokens=10)


@asynccontextmanager
async def _make_env(
    tmp_path: Path,
    acp: _LimitedAcp,
    *,
    ttl_sec: int = 1800,
    reject_second_cb: bool = False,
) -> AsyncIterator[tuple[BridgeController, list[tuple[str, dict[str, Any]]]]]:
    for i in range(4):
        (tmp_path / "dev" / f"p{i}").mkdir(parents=True, exist_ok=True)
    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=42,
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
        max_live_workers=2,
        worker_idle_ttl_sec=ttl_sec,
        status_edit_interval_sec=0.01,
    )
    calls: list[tuple[str, dict[str, Any]]] = []
    answered: set[str] = set()

    def _handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((method, payload))
        if method == "answerCallbackQuery" and reject_second_cb:
            cb_id = str(payload.get("callback_query_id", ""))
            if cb_id in answered:
                return httpx.Response(
                    400, json={"ok": False, "description": "Bad Request: query is too old"}
                )
            answered.add(cb_id)
        res: Any = {"message_id": len(calls)} if method == "sendMessage" else True
        return httpx.Response(200, json={"ok": True, "result": res})

    store = SessionStore(cfg.db_path)
    policy = AccessPolicy(allowed_user_ids=frozenset({42}), admin_user_ids=frozenset({42}))
    try:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http,
            TelegramClient(cfg.bot_token, http_client=http) as tg,
        ):
            ctrl = BridgeController(settings=cfg, client=tg, acp=acp, store=store, policy=policy)
            yield ctrl, calls
    finally:
        store.close()


def _cb(cb_id: str, data: str, *, chat_id: int = 42, tid: int | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"message_id": 10, "chat": {"id": chat_id}}
    if tid is not None:
        msg["message_thread_id"] = tid
    return {"callback_query": {"id": cb_id, "from": {"id": 42}, "data": data, "message": msg}}


@pytest.mark.asyncio
async def test_dm_project_switching_evicts_previous_worker_and_preserves_history(
    tmp_path: Path,
) -> None:
    acp = _LimitedAcp(max_workers=2)
    async with _make_env(tmp_path, acp) as (ctrl, _):
        ctrl.refresh_projects()
        for idx in range(4):
            await ctrl.handle_update(_cb(f"cb-{idx}", f"p:{idx}"))
        assert len(ctrl.loaded_sessions) == 1
        assert len(acp.live) == 1
        assert acp.closed == ["sid-01", "sid-02", "sid-03"]
        assert {r.session_id for r in ctrl.store.list_recent(10)} == {
            "sid-01",
            "sid-02",
            "sid-03",
            "sid-04",
        }
        sess_text, _ = ctrl.build_sessions_screen(42, 0)
        assert "🟢" in sess_text


@pytest.mark.asyncio
async def test_supergroup_three_topics_lru_eviction_and_transparent_resume(
    tmp_path: Path,
) -> None:
    acp = _LimitedAcp(max_workers=2)
    async with _make_env(tmp_path, acp) as (ctrl, _):
        r1 = await ctrl.open_new_session(-1001, 10, str(tmp_path / "dev/p0"), (), announce=False)
        r2 = await ctrl.open_new_session(-1001, 20, str(tmp_path / "dev/p1"), (), announce=False)
        r3 = await ctrl.open_new_session(-1001, 30, str(tmp_path / "dev/p2"), (), announce=False)
        assert acp.live == {r2.session_id, r3.session_id}
        assert acp.closed == [r1.session_id]

        ensured = await ctrl.ensure_session(-1001, 10)
        assert ensured.session_id == r1.session_id
        assert acp.resumed == [r1.session_id]
        assert acp.live == {r3.session_id, r1.session_id}
        assert acp.closed == [r1.session_id, r2.session_id]


@pytest.mark.asyncio
async def test_active_turns_protected_from_eviction(tmp_path: Path) -> None:
    acp = _LimitedAcp(max_workers=2)
    async with _make_env(tmp_path, acp) as (ctrl, _):
        r1 = await ctrl.open_new_session(-1001, 10, str(tmp_path / "dev/p0"), (), announce=False)
        r2 = await ctrl.open_new_session(-1001, 20, str(tmp_path / "dev/p1"), (), announce=False)
        for sid in (r1.session_id, r2.session_id):
            acp.started[sid], acp.gates[sid] = asyncio.Event(), asyncio.Event()
        await ctrl.submit_prompt(-1001, 10, "work 1", [])
        await ctrl.submit_prompt(-1001, 20, "work 2", [])
        await asyncio.gather(acp.started[r1.session_id].wait(), acp.started[r2.session_id].wait())

        with pytest.raises(RuntimeError, match="All agent slots are busy"):
            await ctrl.open_new_session(-1001, 30, str(tmp_path / "dev/p2"), (), announce=False)
        assert acp.closed == []
        assert acp.live == {r1.session_id, r2.session_id}

        for sid in (r1.session_id, r2.session_id):
            acp.gates[sid].set()
        await asyncio.gather(*list(ctrl._active_turns.values()))


@pytest.mark.asyncio
async def test_idle_gc_evicts_expired_but_keeps_active(tmp_path: Path) -> None:
    acp = _LimitedAcp(max_workers=2)
    now = [1000.0]
    async with _make_env(tmp_path, acp, ttl_sec=60) as (ctrl, _):
        ctrl.worker_pool = WorkerPool(acp, max_live_workers=2, clock=lambda: now[0])
        ctrl.scheduler.admin_pool = ctrl.worker_pool
        r1 = await ctrl.open_new_session(-1001, 10, str(tmp_path / "dev/p0"), (), announce=False)
        r2 = await ctrl.open_new_session(-1001, 20, str(tmp_path / "dev/p1"), (), announce=False)
        acp.started[r2.session_id], acp.gates[r2.session_id] = asyncio.Event(), asyncio.Event()
        await ctrl.submit_prompt(-1001, 20, "long turn", [])
        await acp.started[r2.session_id].wait()

        now[0] = 1065.0
        assert await ctrl.reap_idle_workers() == 1
        assert acp.closed == [r1.session_id]
        assert acp.live == {r2.session_id}
        acp.gates[r2.session_id].set()
        await asyncio.gather(*list(ctrl._active_turns.values()))


@pytest.mark.asyncio
async def test_callback_error_fallback_sends_topic_message_when_cb_already_answered(
    tmp_path: Path,
) -> None:
    acp = _LimitedAcp(max_workers=2, fail_new=RuntimeError("boom <tag>"))
    async with _make_env(tmp_path, acp, reject_second_cb=True) as (ctrl, calls):
        ctrl.refresh_projects()
        await ctrl.handle_update(_cb("cb-err", "p:0", chat_id=-1001, tid=77))
    sent = [p for m, p in calls if m == "sendMessage"]
    assert len(sent) == 1
    assert sent[0]["message_thread_id"] == 77
    assert "Action failed" in sent[0]["text"]
    assert "boom &lt;tag&gt;" in sent[0]["text"]
