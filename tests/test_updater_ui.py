"""Hermetic tests for Telegram update UI, fail-closed RBAC, active-turns guard, and post-boot."""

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
from agy_tg.app import _notify_pending_update
from agy_tg.auth import AuthManager
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.updater_apply import ApplyResult, build_pending_marker, write_pending_update
from agy_tg.updater_check import ReleaseChecker, ReleaseInfo, UpdateCheckResult
from agy_tg.updater_ui import CB_UPD, render_release_alert, render_update_screen
from agy_tg.user_store import UserStore


@asynccontextmanager
async def _make_tg(calls: list[tuple[str, dict[str, Any]]]) -> AsyncIterator[TelegramClient]:
    def handler(req: httpx.Request) -> httpx.Response:
        method = req.url.path.rsplit("/", 1)[-1]
        body = json.loads(req.content.decode("utf-8")) if req.content else {}
        calls.append((method, body))
        result: Any = {"message_id": 77} if method in ("sendMessage", "editMessageText") else True
        return httpx.Response(200, json={"ok": True, "result": result})

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http,
        TelegramClient(SecretStr("123:testtoken"), http_client=http) as tg,
    ):
        yield tg


def _cb_update(uid: int, data: str, *, chat_id: int | None = None) -> dict[str, Any]:
    return {
        "update_id": 1,
        "callback_query": {
            "id": "cb-1",
            "from": {"id": uid, "first_name": "User"},
            "data": data,
            "message": {
                "message_id": 50,
                "chat": {"id": chat_id or uid, "type": "private"},
            },
        },
    }


def test_update_ui_escapes_html_and_hides_apply_for_package() -> None:
    rel = ReleaseInfo(
        tag_name="v1.4.0",
        name="v1.4.0",
        html_url="https://github.com/FornaxProject/agy-tg/releases/tag/v1.4.0",
        published_at="2026-12-20T00:00:00Z",
        notes_excerpt="Fix <script>alert(1)</script> & XSS",
        has_verified_assets=True,
    )
    res = UpdateCheckResult("1.3.0", rel, True, "2026-12-20T12:00:00+00:00")

    txt_git, kb_git = render_update_screen(
        res, install_kind="git_checkout", active_turns=0, allow_self_apply=True, locale="en"
    )
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in txt_git
    assert "<script>" not in txt_git
    assert any("v:ask:v1.4.0" in str(row) for row in kb_git["inline_keyboard"])

    _, kb_pkg_ok = render_update_screen(
        res, install_kind="package", active_turns=0, allow_self_apply=True, locale="en"
    )
    assert any("v:ask:v1.4.0" in str(row) for row in kb_pkg_ok["inline_keyboard"])

    unverified = UpdateCheckResult(
        "1.3.0",
        ReleaseInfo(
            tag_name="v1.4.0",
            name="v1.4.0",
            html_url="",
            published_at="",
            notes_excerpt="",
            has_verified_assets=False,
        ),
        True,
        "2026-12-20T12:00:00+00:00",
    )
    _, kb_pkg_no = render_update_screen(
        unverified, install_kind="package", active_turns=0, allow_self_apply=True, locale="en"
    )
    assert not any("v:ask:" in str(row) for row in kb_pkg_no["inline_keyboard"])

    alert_txt, alert_kb = render_release_alert(
        res, install_kind="git_checkout", allow_self_apply=True, locale="ru"
    )
    assert "&lt;script&gt;" in alert_txt
    assert any("v:ask:v1.4.0" in str(row) for row in alert_kb["inline_keyboard"])


@pytest.mark.asyncio
async def test_update_callbacks_rbac_busy_guard_and_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    applied_tags: list[str] = []
    restarted_units: list[str] = []

    def gh_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "tag_name": "v1.4.0",
                "name": "v1.4.0",
                "html_url": "https://github.com/FornaxProject/agy-tg/releases/tag/v1.4.0",
                "published_at": "2026-12-20T10:00:00Z",
                "draft": False,
                "prerelease": False,
                "body": "Self-update release",
                "assets": [{"name": "SHA256SUMS.txt"}, {"name": "SHA256SUMS.txt.bundle"}],
            },
        )

    cfg = Settings(
        bot_token=SecretStr("123:testtoken"),
        owner_id=100,
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
    )
    store = SessionStore(cfg.db_path)
    user_store = UserStore(store.conn)
    user_store.upsert_user(user_id=200, role="guest", display_name="Guest")
    auth = AuthManager(settings=cfg, store=store, user_store=user_store)
    checker = ReleaseChecker(
        repo="FornaxProject/agy-tg",
        state_path=tmp_path / "update_state.json",
        current_version_fn=lambda: "1.3.0",
        transport=httpx.MockTransport(gh_handler),
    )

    async def fake_apply(tag: str) -> ApplyResult:
        applied_tags.append(tag)
        return ApplyResult(
            True,
            "1.3.0",
            tag,
            backup_path=str(tmp_path / "state.db.pre-v1.4.0.bak"),
            prev_commit="abc",
            detail="applied",
        )

    async def fake_restart(unit: str) -> tuple[bool, str]:
        restarted_units.append(unit)
        return (True, "restarting")

    async with _make_tg(calls) as tg:
        ctrl = BridgeController(
            settings=cfg,
            client=tg,
            acp=AcpClient("agy"),
            store=store,
            policy=AccessPolicy(allowed_user_ids=frozenset({100}), admin_user_ids=frozenset({100})),
            auth=auth,
            release_checker=checker,
            apply_update_fn=fake_apply,
            restart_service_fn=fake_restart,
        )

        # Guest must be blocked fail-closed
        await ctrl.handle_update(_cb_update(200, CB_UPD.encode("go", "v1.4.0")))
        assert applied_tags == []

        # Owner blocked while active turn is running
        busy_task = asyncio.create_task(asyncio.sleep(10))
        ctrl._active_turns[(100, 0, "sid-1")] = busy_task
        try:
            await ctrl.handle_update(_cb_update(100, CB_UPD.encode("go", "v1.4.0")))
            assert applied_tags == []
            assert any(m == "answerCallbackQuery" and b.get("show_alert") is True for m, b in calls)
        finally:
            busy_task.cancel()
            ctrl._active_turns.clear()

        # Owner check + apply under systemd (deferred restart runs after message is sent)
        ctrl.update_restart_delay_sec = 0.02
        monkeypatch.setenv("INVOCATION_ID", "unit-run-1")
        await ctrl.handle_update(_cb_update(100, CB_UPD.encode("chk")))
        await ctrl.handle_update(_cb_update(100, CB_UPD.encode("go", "v1.4.0")))

        assert applied_tags == ["v1.4.0"]
        assert restarted_units == []  # deferred so polling can advance getUpdates offset first
        await asyncio.sleep(0.05)
        assert restarted_units == ["agy-tg.service"]
        marker = tmp_path / "update_pending.json"
        assert marker.is_file()

        # Post-boot confirmation consumes marker and notifies owner
        monkeypatch.setattr("agy_tg.app.resolve_version", lambda: "1.4.0")
        calls.clear()
        await _notify_pending_update(cfg, tg, auth)
        assert not marker.exists()
        assert any(m == "sendMessage" and "v1.4.0" in str(b.get("text", "")) for m, b in calls)
    store.close()


@pytest.mark.asyncio
async def test_post_boot_mismatch_reports_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    cfg = Settings(
        bot_token=SecretStr("123:testtoken"),
        owner_id=100,
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
    )
    store = SessionStore(cfg.db_path)
    auth = AuthManager(settings=cfg, store=store, user_store=UserStore(store.conn))
    res = ApplyResult(
        True,
        "1.3.0",
        "v1.4.0",
        backup_path=str(tmp_path / "state.db.pre-v1.4.0.bak"),
        detail="applied",
    )
    write_pending_update(tmp_path / "update_pending.json", build_pending_marker(res, chat_id=100))
    monkeypatch.setattr("agy_tg.app.resolve_version", lambda: "1.3.0")
    async with _make_tg(calls) as tg:
        await _notify_pending_update(cfg, tg, auth)
    store.close()
    assert any(
        m == "sendMessage" and "state.db.pre-v1.4.0.bak" in str(b.get("text", "")) for m, b in calls
    )
