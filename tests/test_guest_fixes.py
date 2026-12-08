"""Regression tests for guest shell brain path, guest personal quota, and owner session scoping."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import SecretStr

from agy_tg.acp_types import ModelChoice
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.permission_guard import GuestPermissionGuard
from agy_tg.quota import QuotaRow, bucket_ids_for_model
from agy_tg.quota_limits import add_quota_usage
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.ui_menus import CB_NAV, render_main_menu


class _FakeTg:
    async def call_method(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        return {"message_id": 1}

    async def edit_message_text(self, *args: Any, **kwargs: Any) -> Any:
        return {"message_id": 1}

    async def answer_callback_query(self, *args: Any, **kwargs: Any) -> Any:
        return True


class _FakeAcp:
    def __init__(self) -> None:
        self.available_models = [ModelChoice("gemini-4-neon", "Gemini 4 Neon")]
        self.available_efforts = ["low", "high"]
        self.process_epoch = 1
        self.is_running = True


def test_permission_guard_allows_own_brain_in_shell_and_blocks_secrets(tmp_path: Path) -> None:
    root = tmp_path / "agy-guest"
    guard = GuestPermissionGuard(
        guest_data_root=root,
        session_owner_lookup=lambda sid: 200 if sid == "sid-abc" else None,
        allow_sandbox_shell=True,
    )
    own_img = (
        root / ".gemini" / "antigravity-cli" / "brain" / "sid-abc" / ".user_uploaded" / "a.jpg"
    )
    other_img = root / ".gemini" / "antigravity-cli" / "brain" / "sid-other" / "a.jpg"
    traversal = (
        root
        / ".gemini"
        / "antigravity-cli"
        / "brain"
        / "sid-abc"
        / ".."
        / ".."
        / "antigravity-oauth-token"
    )

    def _run_params(cmd: str) -> dict[str, Any]:
        return {
            "toolCall": {"name": "run_command", "kind": "execute", "args": {"CommandLine": cmd}}
        }

    assert guard.evaluate("sid-abc", _run_params(f"python3 -c \"open('{own_img}')\"")) is True
    assert guard.evaluate("sid-abc", _run_params(f"cat '{other_img}'")) is False
    assert guard.evaluate("sid-abc", _run_params(f"cat '{traversal}'")) is False
    assert (
        guard.evaluate("sid-abc", _run_params("cat ~/.gemini/antigravity-cli/settings.json"))
        is False
    )
    assert (
        guard.evaluate(
            "sid-abc",
            _run_params("cat /var/lib/agy-guest/.gemini/antigravity-cli/antigravity-oauth-token"),
        )
        is False
    )


@pytest.mark.asyncio
async def test_guest_personal_quota_screen_and_menu_button(tmp_path: Path) -> None:
    b5, bw = bucket_ids_for_model("gemini-4-neon")
    rows = [
        QuotaRow(
            "Gemini 4", "5h", 85, "2026-12-09T10:00:00Z", bucket_id=b5, remaining_fraction=0.85
        ),
        QuotaRow(
            "Gemini 4", "weekly", 70, "2026-12-15T10:00:00Z", bucket_id=bw, remaining_fraction=0.70
        ),
    ]

    async def _fetch() -> list[QuotaRow]:
        return rows

    cfg = Settings(
        bot_token=SecretStr("123:TEST"),
        owner_id=100,
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
    )
    store = SessionStore(cfg.db_path)
    policy = AccessPolicy(allowed_user_ids=frozenset({100}), admin_user_ids=frozenset({100}))
    ctrl = BridgeController(
        settings=cfg,
        client=cast(Any, _FakeTg()),
        acp=cast(Any, _FakeAcp()),
        store=store,
        policy=policy,
        quota_fetcher=_fetch,
        guest_quota_fetcher=_fetch,
    )
    ctrl.user_store.upsert_user(
        user_id=200,
        role="guest",
        username="guest1",
        display_name="Guest One",
        assigned_model="gemini-4-neon",
        limit_5h_pct=10.0,
        limit_weekly_pct=10.0,
    )
    add_quota_usage(
        ctrl.user_store,
        200,
        b5,
        window_reset_at="2026-12-09T10:00:00Z",
        delta_fraction=0.003,
        tokens=1000,
    )

    _menu_txt, menu_kb = render_main_menu(
        projects_root=cfg.projects_root,
        rec=None,
        models=[],
        is_busy=False,
        thread_id=0,
        is_owner=False,
    )
    cbs = [btn["callback_data"] for row in menu_kb["inline_keyboard"] for btn in row]
    assert CB_NAV.encode("quota") in cbs

    html, _kb = await ctrl.build_quota_screen(user_id=200)
    assert "My quota allowance" in html
    assert "97%" in html
    assert "0.3% / 10%" in html
    assert "Guest usage" not in html


def test_owner_sessions_screen_hides_guest_sessions(tmp_path: Path) -> None:
    cfg = Settings(
        bot_token=SecretStr("123:TEST"),
        owner_id=100,
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
    )
    store = SessionStore(cfg.db_path)
    policy = AccessPolicy(allowed_user_ids=frozenset({100}), admin_user_ids=frozenset({100}))
    ctrl = BridgeController(
        settings=cfg,
        client=cast(Any, _FakeTg()),
        acp=cast(Any, _FakeAcp()),
        store=store,
        policy=policy,
    )
    ctrl.store.upsert(
        chat_id=100,
        thread_id=1,
        session_id="own-sid",
        cwd=str(tmp_path / "projects/myproj"),
        extra_dirs=(),
        model="gemini-4-neon",
        effort="high",
        title="Owner Proj",
        user_id=100,
    )
    ctrl.store.upsert(
        chat_id=100,
        thread_id=2,
        session_id="legacy-sid",
        cwd=str(tmp_path / "projects/old"),
        extra_dirs=(),
        model="gemini-4-neon",
        effort="high",
        title="Legacy Proj",
        user_id=0,
    )
    ctrl.store.upsert(
        chat_id=200,
        thread_id=0,
        session_id="guest-sid",
        cwd=str(tmp_path / "guest/200"),
        extra_dirs=(),
        model="gemini-4-carbon",
        effort="low",
        title="Secret Guest Chat",
        mode="guest",
        user_id=200,
    )

    text, kb = ctrl.build_sessions_screen(100, 1, user_id=100)
    rendered = text + str(kb)
    assert "myproj" in rendered or "Owner Proj" in rendered
    assert "old" in rendered or "Legacy Proj" in rendered
    assert "Secret Guest Chat" not in rendered
    assert "guest-sid" not in rendered
    assert (
        ctrl.store.get_by_session_id("guest-sid", user_id=100, include_legacy_unowned=True) is None
    )
    assert (
        ctrl.store.get_by_session_id("own-sid", user_id=100, include_legacy_unowned=True)
        is not None
    )
    assert (
        ctrl.store.get_by_session_id("legacy-sid", user_id=100, include_legacy_unowned=True)
        is not None
    )
