"""Async navigation tests for /start, reply buttons, and in-place callback editing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import AcpSessionInfo, ModelChoice
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.ui_menus import BTN_MENU, BTN_PROJECT, CB_MODEL, CB_NAV, CB_PROJECT, REPLY_KEYBOARD


class _StubAcp(AcpClient):
    """In-memory ACP client double without spawning a subprocess."""

    def __init__(self) -> None:
        super().__init__("agy")
        self.available_models = [
            ModelChoice("gemini-4-neon", "Gemini 4 Neon"),
            ModelChoice("claude-sonnet-5-5", "Claude Sonnet 5.5"),
        ]
        self.available_efforts = ["low", "high"]
        self.closed: list[str] = []
        self.model_updates: list[tuple[str, str]] = []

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
        return AcpSessionInfo("sid-new", model or "gemini-4-neon", effort or "high")

    async def resume_session(
        self, *, session_id: str, cwd: str, extra_dirs: tuple[str, ...] = ()
    ) -> AcpSessionInfo:
        return AcpSessionInfo(session_id, "gemini-4-neon", "high")

    async def set_model(self, session_id: str, model_id: str, *, effort: str | None = None) -> None:
        self.model_updates.append((session_id, model_id))

    async def close_session(self, session_id: str) -> None:
        self.closed.append(session_id)


@pytest.mark.asyncio
async def test_start_reply_buttons_and_inplace_callback_navigation(tmp_path: Path) -> None:
    (tmp_path / "infra" / "agy-tg").mkdir(parents=True)
    calls: list[tuple[str, dict[str, Any]]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((method, payload))
        result: Any = {"message_id": len(calls)} if method == "sendMessage" else True
        return httpx.Response(200, json={"ok": True, "result": result})

    http = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=777,
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
        locale="ru",
    )
    acp = _StubAcp()
    store = SessionStore(cfg.db_path)
    policy = AccessPolicy(allowed_user_ids=frozenset({777}), admin_user_ids=frozenset({777}))

    async with TelegramClient(cfg.bot_token, http_client=http) as tg:
        ctrl = BridgeController(settings=cfg, client=tg, acp=acp, store=store, policy=policy)
        try:
            store.upsert(
                chat_id=777,
                thread_id=0,
                session_id="sid-existing",
                cwd=str(tmp_path / "infra" / "agy-tg"),
                extra_dirs=(),
                model="gemini-4-neon",
                effort="high",
                title="infra/agy-tg",
            )
            await ctrl.handle_update(
                {"message": {"from": {"id": 777}, "chat": {"id": 777}, "text": "/start"}}
            )
            assert [m for m, _ in calls] == ["sendMessage", "sendMessage"]
            assert calls[0][1]["reply_markup"] == REPLY_KEYBOARD
            assert "inline_keyboard" in calls[1][1]["reply_markup"]

            await ctrl.handle_update(
                {"message": {"from": {"id": 777}, "chat": {"id": 777}, "text": BTN_PROJECT}}
            )
            assert "Выбор проекта" in calls[-1][1]["text"]

            await ctrl.handle_update(
                {"message": {"from": {"id": 777}, "chat": {"id": 777}, "text": BTN_MENU}}
            )
            assert "Antigravity · агент" in calls[-1][1]["text"]

            # Switching model edits the active screen in place.
            await ctrl.handle_update(
                {
                    "callback_query": {
                        "id": "cb-model",
                        "from": {"id": 777},
                        "data": CB_MODEL.encode(1),
                        "message": {"message_id": 2, "chat": {"id": 777}},
                    }
                }
            )
            assert acp.model_updates == [("sid-existing", "claude-sonnet-5-5")]
            assert any(m == "editMessageText" for m, _ in calls)

            # Selecting project after cold index refresh updates menu in place.
            ctrl.project_index = []
            await ctrl.handle_update(
                {
                    "callback_query": {
                        "id": "cb-proj",
                        "from": {"id": 777},
                        "data": CB_PROJECT.encode(0),
                        "message": {"message_id": 2, "chat": {"id": 777}},
                    }
                }
            )
            rec = store.get(777, 0)
            assert rec is not None and rec.session_id == "sid-new"

            # Close confirmation + execution.
            await ctrl.handle_update(
                {
                    "callback_query": {
                        "id": "cb-ask",
                        "from": {"id": 777},
                        "data": CB_NAV.encode("close_ask"),
                        "message": {"message_id": 2, "chat": {"id": 777}},
                    }
                }
            )
            assert any(
                m == "editMessageText" and "Закрыть сессию?" in p.get("text", "") for m, p in calls
            )

            await ctrl.handle_update(
                {
                    "callback_query": {
                        "id": "cb-ok",
                        "from": {"id": 777},
                        "data": CB_NAV.encode("close_ok"),
                        "message": {"message_id": 2, "chat": {"id": 777}},
                    }
                }
            )
            assert acp.closed == ["sid-existing", "sid-new"]
            assert store.get(777, 0) is None
        finally:
            store.close()
            await http.aclose()
