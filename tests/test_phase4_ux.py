"""Unit tests for Phase 4 UX: quota overlap guard, guest summary, quick cmds, pinned card."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import SecretStr

from agy_tg.acp_types import ModelChoice
from agy_tg.callbacks import dispatch_callback
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.pinned_status import refresh_pinned_status, toggle_pinned_status
from agy_tg.quota import QuotaRow, bucket_ids_for_model
from agy_tg.quota_guard import QuotaOverlapGuard, summarize_guest_usage
from agy_tg.quota_limits import add_quota_usage
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.ui_menus import CB_NAV, render_main_menu, render_quota_screen


class _FakeTg:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.edits: list[tuple[int, int, str]] = []
        self.answers: list[tuple[str, str]] = []
        self._mid = 500

    async def call_method(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        data = dict(payload or {})
        self.calls.append((method, data))
        if method == "sendMessage":
            self._mid += 1
            return {"message_id": self._mid}
        return True

    async def edit_message_text(
        self, chat_id: int, message_id: int, text: str, **kwargs: Any
    ) -> Any:
        self.edits.append((chat_id, message_id, text))
        return {"message_id": message_id}

    async def answer_callback_query(
        self, callback_query_id: str, *, text: str = "", show_alert: bool = False
    ) -> Any:
        self.answers.append((callback_query_id, text))
        return True


class _FakeAcp:
    def __init__(self) -> None:
        self.available_models = [ModelChoice("gemini-4-neon", "Gemini 4 Neon")]
        self.available_efforts = ["low", "high"]
        self.process_epoch = 1
        self.is_running = True


def _make_ctrl(tmp_path: Path) -> tuple[BridgeController, _FakeTg]:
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
    )
    return ctrl, tg


def test_quota_overlap_guard_and_guest_summary(tmp_path: Path) -> None:
    guard = QuotaOverlapGuard()
    win_clean = guard.begin_guest_window()
    assert not guard.had_owner_overlap(win_clean)

    with guard.track_owner_turn():
        assert guard.had_owner_overlap(win_clean)
        win_during = guard.begin_guest_window()
        assert guard.had_owner_overlap(win_during)
    assert guard.had_owner_overlap(win_clean)
    assert guard.had_owner_overlap(win_during)

    win_after = guard.begin_guest_window()
    assert not guard.had_owner_overlap(win_after)

    ctrl, _tg = _make_ctrl(tmp_path)
    ctrl.user_store.upsert_user(user_id=200, role="guest", username="bob", display_name="Bob")
    b5, bw = bucket_ids_for_model("gemini-4-carbon")
    rows = [
        QuotaRow(
            "Gemini 4",
            "5h",
            90,
            "2026-12-09T10:00:00Z",
            bucket_id=b5,
            remaining_fraction=0.9,
        ),
        QuotaRow(
            "Gemini 4",
            "weekly",
            80,
            "2026-12-15T10:00:00Z",
            bucket_id=bw,
            remaining_fraction=0.8,
        ),
    ]
    add_quota_usage(
        ctrl.user_store,
        200,
        b5,
        window_reset_at="2026-12-09T10:00:00Z",
        delta_fraction=0.025,
        tokens=500,
    )
    summary = summarize_guest_usage(ctrl.user_store, rows, default_model="gemini-4-carbon")
    assert summary.total_5h_pct == pytest.approx(2.5)
    assert len(summary.entries) == 1
    html, _kb = render_quota_screen(rows, guest_summary=summary)
    assert "Расход гостей" in html and "Bob" in html and "2.5%" in html


@pytest.mark.asyncio
async def test_pinned_status_toggle_and_refresh(tmp_path: Path) -> None:
    ctrl, tg = _make_ctrl(tmp_path)
    rec = ctrl.store.upsert(
        chat_id=100,
        thread_id=7,
        session_id="s1",
        cwd=str(tmp_path / "projects/demo"),
        extra_dirs=(),
        model="gemini-4-neon",
        effort="high",
        mode="project",
        user_id=100,
    )
    assert ctrl.store.get_pinned_msg_id(100, 7) is None

    assert await toggle_pinned_status(ctrl, 100, 7) is True
    mid = ctrl.store.get_pinned_msg_id(100, 7)
    assert mid is not None
    assert any(m == "pinChatMessage" and p["message_id"] == mid for m, p in tg.calls)

    ctrl.store.upsert(
        chat_id=100,
        thread_id=7,
        session_id=rec.session_id,
        cwd=rec.cwd,
        extra_dirs=(),
        model="gemini-4-neon",
        effort="max",
        mode="project",
        user_id=100,
    )
    await refresh_pinned_status(ctrl, 100, 7)
    assert tg.edits and "max" in tg.edits[-1][2]

    assert await toggle_pinned_status(ctrl, 100, 7) is False
    assert ctrl.store.get_pinned_msg_id(100, 7) is None
    assert any(m == "unpinChatMessage" and p["message_id"] == mid for m, p in tg.calls)


@pytest.mark.asyncio
async def test_quick_commands_in_menu_and_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctrl, _tg = _make_ctrl(tmp_path)
    rec = ctrl.store.upsert(
        chat_id=100,
        thread_id=0,
        session_id="s1",
        cwd=str(tmp_path / "projects/demo"),
        extra_dirs=(),
        model="gemini-4-neon",
        effort="high",
        mode="project",
        user_id=100,
    )
    _text, kb = render_main_menu(
        projects_root=ctrl.cfg.projects_root,
        rec=rec,
        models=[],
        is_busy=False,
        thread_id=0,
        is_owner=True,
    )
    all_cbs = [btn["callback_data"] for row in kb["inline_keyboard"] for btn in row]
    assert CB_NAV.encode("qcmd", "plan") in all_cbs
    assert CB_NAV.encode("qcmd", "fix") in all_cbs
    assert CB_NAV.encode("qcmd", "code-audit") in all_cbs
    assert CB_NAV.encode("pin") in all_cbs

    submitted: list[str] = []

    async def _fake_submit(
        chat_id: int, thread_id: int, text: str, photos: list[Any], **kw: Any
    ) -> None:
        submitted.append(text)

    monkeypatch.setattr(ctrl, "submit_prompt", _fake_submit)
    cb = {
        "id": "cb1",
        "data": CB_NAV.encode("qcmd", "plan"),
        "from": {"id": 100},
        "message": {"chat": {"id": 100}, "message_id": 10},
    }
    await dispatch_callback(ctrl, cb, actor_uid=100)
    assert submitted == ["/plan"]
