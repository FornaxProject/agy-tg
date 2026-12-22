"""Reliability regression tests for H-01, H-02, M-02, M-07, M-08, and L-03."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.admin_ui import render_user_card
from agy_tg.auth import ActorInfo, AuthManager
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.markdown_html import md_to_tg_html
from agy_tg.pinned_status import refresh_pinned_status
from agy_tg.quota import QuotaRow, bucket_ids_for_model
from agy_tg.quota_limits import add_quota_usage, check_guest_quota, record_guest_quota_delta
from agy_tg.render import edit_message_safe
from agy_tg.screen_builders import build_quota_screen
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.ui_pickers import render_projects_screen
from agy_tg.user_store import UserStore


@pytest.mark.asyncio
async def test_http_400_description_parsed_for_edit_safe_and_pinned_status(tmp_path: Path) -> None:
    responses = [
        httpx.Response(
            400, json={"ok": False, "description": "Bad Request: message is not modified"}
        ),
        httpx.Response(
            400, json={"ok": False, "description": "Bad Request: message to edit not found"}
        ),
    ]

    def _handler(_req: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=100,
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
    )
    store = SessionStore(cfg.db_path)
    store.upsert(
        chat_id=100,
        thread_id=0,
        session_id="s1",
        cwd=str(tmp_path),
        extra_dirs=(),
        model="m",
        effort="h",
    )
    store.set_pinned_msg_id(100, 0, 777)
    try:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http,
            TelegramClient(cfg.bot_token, http_client=http) as tg,
        ):
            await edit_message_safe(tg, 100, 777, "same")
            ctrl = BridgeController(
                settings=cfg,
                client=tg,
                acp=AcpClient("agy"),
                store=store,
                policy=AccessPolicy(frozenset({100}), frozenset({100})),
            )
            await refresh_pinned_status(ctrl, 100, 0)
            assert store.get_pinned_msg_id(100, 0) is None
    finally:
        store.close()


@pytest.mark.asyncio
async def test_quota_fail_closed_baseline_guard_and_guest_summary_rows(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "state.db")
    user_store = UserStore(store.conn)
    try:
        future_reset = (datetime.now(UTC) + timedelta(hours=3)).isoformat()
        guest = user_store.upsert_user(
            user_id=200,
            role="guest",
            display_name="Alice",
            assigned_model="gemini-4-carbon",
            limit_5h_pct=10.0,
            limit_weekly_pct=20.0,
        )
        b5, _bw = bucket_ids_for_model("gemini-4-carbon")
        add_quota_usage(
            user_store,
            200,
            b5,
            window_reset_at=future_reset,
            delta_fraction=0.12,
            tokens=100,
        )
        res = check_guest_quota(
            user=guest,
            model_id="gemini-4-carbon",
            rows=[],
            user_store=user_store,
            fetch_failed=True,
        )
        assert not res.allowed

        deltas = record_guest_quota_delta(
            user_id=200,
            model_id="gemini-4-carbon",
            before_buckets={},
            after_rows=[QuotaRow("Gemini Pro", "5h", 20, future_reset, b5, 0.2)],
            tokens=50,
            user_store=user_store,
            before_fetch_ok=False,
        )
        assert deltas["5h"] == 0.0

        cfg = Settings(
            bot_token=SecretStr("123:test"),
            owner_id=100,
            projects_root=tmp_path,
            db_path=tmp_path / "state.db",
            guest_enabled=True,
        )
        owner_reset = (datetime.now(UTC) + timedelta(hours=4)).isoformat()

        async def _owner_q() -> list[QuotaRow]:
            return [QuotaRow("Gemini Pro", "5h", 90, owner_reset, b5, 0.9)]

        async def _guest_q() -> list[QuotaRow]:
            return [QuotaRow("Gemini Pro", "5h", 88, future_reset, b5, 0.88)]

        async with (
            httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"ok": True}))
            ) as http,
            TelegramClient(cfg.bot_token, http_client=http) as tg,
        ):
            ctrl = BridgeController(
                settings=cfg,
                client=tg,
                acp=AcpClient("agy"),
                store=store,
                policy=AccessPolicy(frozenset({100}), frozenset({100})),
                guest_acp=AcpClient("agy"),
                quota_fetcher=_owner_q,
                guest_quota_fetcher=_guest_q,
            )
            html, _kb = await build_quota_screen(ctrl, user_id=100)
            assert "Alice" in html and "12.0%" in html
    finally:
        store.close()


def test_rbac_edge_cases_pickers_markdown_and_user_card_escape(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "state.db")
    user_store = UserStore(store.conn)
    try:
        user_store.upsert_user(user_id=111, role="owner")
        cfg = Settings(
            bot_token=SecretStr("123:test"),
            owner_id=222,
            projects_root=tmp_path,
            db_path=tmp_path / "state.db",
            guest_enabled=True,
        )
        auth = AuthManager(settings=cfg, store=store, user_store=user_store)
        assert auth.get_role(222) == "owner"
        assert auth.get_role(111) is None

        link = auth.create_invite_link()
        raw_inv = link.split("inv_", 1)[1]
        owner_actor = ActorInfo(222, "adm", "Admin", 222, "private", 0)
        assert auth.try_redeem_invite(owner_actor, raw_inv) is None
        assert auth.get_role(222) == "owner"
        guest_actor = ActorInfo(333, "bad<script>", "User", 333, "private", 0)
        redeemed = auth.try_redeem_invite(guest_actor, raw_inv)
        assert redeemed is not None
        card_txt, _ = render_user_card(
            redeemed,
            [],
            "0%",
            default_model=cfg.guest_default_model,
            default_effort=cfg.guest_default_effort,
        )
        assert "<script>" not in card_txt and "&lt;script&gt;" in card_txt
    finally:
        store.close()

    long_group = "very:long:" + ("б" * 30)
    _txt, kb = render_projects_screen([f"{long_group}/app"], group="#0")
    assert kb["inline_keyboard"] and json.dumps(kb)

    html_code = md_to_tg_html("```python  \r\nprint(1)\r\n```")
    assert "<pre><code>print(1)</code></pre>" in html_code
    html_overlap = md_to_tg_html("**a *b** c*")
    assert "<b>a *b</b>" in html_overlap and "<i>" not in html_overlap
