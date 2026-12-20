"""Hermetic tests for v1.6.2 hardening: polling heartbeat, /update, LRU caps, history pruning."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.auth import AuthManager
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController, _BoundedDict
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.tg_kit.polling import PollingConfig, run_polling
from agy_tg.updater_check import ReleaseChecker
from agy_tg.user_store import UserStore


def test_bounded_dict_evicts_oldest_and_refreshes_on_rewrite() -> None:
    d: _BoundedDict[str, int] = _BoundedDict(maxlen=2)
    d["a"] = 1
    d["b"] = 2
    d["a"] = 10  # refresh "a", so "b" is now oldest
    d["c"] = 3
    assert list(d.items()) == [("a", 10), ("c", 3)]


def test_session_history_prune_keeps_newest_and_active_sessions(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "state.db")
    try:
        # Bind s-0 to thread 2 first (oldest), then cycle thread 1 through s-1..s-4.
        store.upsert(
            chat_id=10,
            thread_id=2,
            session_id="s-0",
            cwd="/tmp/p",
            extra_dirs=(),
            model="m",
            effort="low",
            user_id=100,
        )
        for i in range(1, 5):
            store.upsert(
                chat_id=10,
                thread_id=1,
                session_id=f"s-{i}",
                cwd="/tmp/p",
                extra_dirs=(),
                model="m",
                effort="low",
                user_id=100,
            )
        deleted = store.prune_history(user_id=100, max_per_user=2)
        assert deleted == 2
        remaining = {r.session_id for r in store.list_recent(limit=20, user_id=100)}
        assert remaining == {"s-0", "s-3", "s-4"}
    finally:
        store.close()


@pytest.mark.asyncio
async def test_polling_invokes_heartbeat_and_update_command_is_owner_only(tmp_path: Path) -> None:
    beats = 0
    stop_event = asyncio.Event()

    async def noop_handler(_upd: dict[str, Any]) -> None:
        return None

    def _beat() -> None:
        nonlocal beats
        beats += 1

    def poll_handler(_req: httpx.Request) -> httpx.Response:
        stop_event.set()
        return httpx.Response(200, json={"ok": True, "result": []})

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(poll_handler)) as http,
        TelegramClient(SecretStr("123:test"), http_client=http) as tg,
    ):
        await run_polling(
            tg,
            noop_handler,
            config=PollingConfig(poll_seconds=0),
            stop_event=stop_event,
            on_poll_ok=_beat,
        )
    assert beats == 1

    # Verify /update command: owner gets update screen, guest gets owner-only refusal.
    sent: list[dict[str, Any]] = []

    def tg_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8")) if req.content else {}
        sent.append(body)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 77}})

    gh_transport = httpx.MockTransport(
        lambda _req: httpx.Response(
            200,
            json={
                "tag_name": "v9.9.9",
                "name": "v9.9.9",
                "html_url": "https://github.com/FornaxProject/agy-tg/releases/tag/v9.9.9",
                "published_at": "2026-12-20T00:00:00Z",
                "body": "Test release",
                "assets": [{"name": "SHA256SUMS.txt"}],
            },
        )
    )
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
    checker = ReleaseChecker(
        repo="FornaxProject/agy-tg",
        state_path=tmp_path / "update_state.json",
        transport=gh_transport,
    )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(tg_handler)) as http3,
        TelegramClient(cfg.bot_token, http_client=http3) as tg3,
    ):
        ctrl = BridgeController(
            settings=cfg,
            client=tg3,
            acp=AcpClient("agy"),
            store=store,
            policy=AccessPolicy(allowed_user_ids=frozenset({100, 200})),
            auth=auth,
            release_checker=checker,
        )
        await ctrl.handle_update(
            {
                "update_id": 1,
                "message": {
                    "message_id": 10,
                    "chat": {"id": 200, "type": "private"},
                    "from": {"id": 200, "is_bot": False},
                    "text": "/update",
                },
            }
        )
        assert "v9.9.9" not in str(sent[-1].get("text", ""))

        await ctrl.handle_update(
            {
                "update_id": 2,
                "message": {
                    "message_id": 11,
                    "chat": {"id": 100, "type": "private"},
                    "from": {"id": 100, "is_bot": False},
                    "text": "/update",
                },
            }
        )
        assert "v9.9.9" in str(sent[-1].get("text", ""))
    store.close()
