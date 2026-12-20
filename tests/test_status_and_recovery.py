"""Hermetic tests for `/status` owner dashboard and SQLite in-flight turn recovery."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.app import _recover_interrupted_turns
from agy_tg.auth import AuthManager
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.status_ui import format_uptime, read_process_rss_mb
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.user_store import UserStore


def test_format_uptime_and_rss_positive() -> None:
    assert format_uptime(42) == "42s"
    assert format_uptime(135) == "2m 15s"
    assert format_uptime(7500) == "2h 5m"
    assert format_uptime(90000) == "1d 1h"
    assert read_process_rss_mb() > 0


@pytest.mark.asyncio
async def test_status_command_owner_only_and_in_flight_recovery(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        method = req.url.path.rsplit("/", 1)[-1]
        body = json.loads(req.content.decode("utf-8")) if req.content else {}
        calls.append((method, body))
        res: Any = {"message_id": 88} if method in ("sendMessage", "editMessageText") else True
        return httpx.Response(200, json={"ok": True, "result": res})

    cfg = Settings(
        bot_token=SecretStr("123:test"),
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

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http,
        TelegramClient(cfg.bot_token, http_client=http) as tg,
    ):
        ctrl = BridgeController(
            settings=cfg,
            client=tg,
            acp=AcpClient("agy"),
            store=store,
            policy=AccessPolicy(allowed_user_ids=frozenset({100}), admin_user_ids=frozenset({100})),
            auth=auth,
        )

        # Guest must be rejected from /status
        await ctrl.handle_update(
            {
                "message": {
                    "chat": {"id": 200, "type": "private"},
                    "from": {"id": 200, "first_name": "Guest"},
                    "text": "/status",
                }
            }
        )
        assert any(
            m == "sendMessage" and "administrator" in str(p.get("text", "")).lower()
            for m, p in calls
        )
        calls.clear()

        # Owner receives full /status dashboard with RAM, hosts, and voice status
        await ctrl.handle_update(
            {
                "message": {
                    "chat": {"id": 100, "type": "private"},
                    "from": {"id": 100, "first_name": "Owner"},
                    "text": "/status",
                }
            }
        )
        assert any(
            m == "sendMessage"
            and "System Status" in str(p.get("text", ""))
            and "MB" in str(p.get("text", ""))
            for m, p in calls
        )

        # Persist an in-flight turn (simulating crash/OOM) and recover on startup
        store.record_in_flight(
            chat_id=100,
            thread_id=0,
            message_id=555,
            session_id="sid-crash",
            host_id="local",
            label="oss/agy-tg",
            locale="ru",
        )
        calls.clear()
        recovered = await _recover_interrupted_turns(tg, store)
        assert recovered == 1
        assert store.pop_all_in_flight() == []
        assert any(
            m == "editMessageText"
            and p.get("message_id") == 555
            and "перезапуском" in str(p.get("text", ""))
            and p.get("reply_markup") == {"inline_keyboard": []}
            for m, p in calls
        )
    store.close()
