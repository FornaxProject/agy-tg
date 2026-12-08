"""i18n parity gate and per-user locale switching tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import SecretStr

from agy_tg.acp_types import ModelChoice, system_append_for_mode
from agy_tg.callbacks import dispatch_callback
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.i18n import (
    SUPPORTED_LOCALES,
    extract_placeholders,
    list_locale_keys,
    load_catalog,
    normalize_locale,
    t,
)
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.ui_menus import CB_NAV, render_main_menu


def test_i18n_catalog_parity_and_placeholders() -> None:
    en_keys = list_locale_keys("en")
    assert len(en_keys) >= 50
    for loc in SUPPORTED_LOCALES:
        loc_keys = list_locale_keys(loc)
        assert loc_keys == en_keys, f"Key mismatch for {loc}: diff={loc_keys ^ en_keys}"
        en_cat = load_catalog("en")
        loc_cat = load_catalog(loc)
        for key in en_keys:
            assert loc_cat[key].strip(), f"Empty translation for {loc}:{key}"
            assert extract_placeholders(loc_cat[key]) == extract_placeholders(en_cat[key]), (
                f"Placeholder mismatch for {loc}:{key}"
            )


def test_normalize_locale_and_system_prompt() -> None:
    assert normalize_locale("ru-RU") == "ru"
    assert normalize_locale("en_US") == "en"
    assert normalize_locale("fr", default="en") == "en"
    assert "English" in system_append_for_mode("project", locale="en")
    assert "Russian" in system_append_for_mode("project", locale="ru")
    assert t("menu.stop", locale="en") == "🚫 Stop"
    assert t("menu.stop", locale="ru") == "🚫 Стоп"


class _FakeTg:
    def __init__(self) -> None:
        self.edits: list[str] = []
        self.answers: list[str] = []

    async def call_method(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        if method == "editMessageText" and payload and isinstance(payload.get("text"), str):
            self.edits.append(payload["text"])
        return {"message_id": 1}

    async def edit_message_text(
        self, chat_id: int, message_id: int, text: str, **kwargs: Any
    ) -> Any:
        self.edits.append(text)
        return {"message_id": message_id}

    async def answer_callback_query(
        self, callback_query_id: str, *, text: str = "", show_alert: bool = False
    ) -> Any:
        self.answers.append(text)
        return True


class _FakeAcp:
    def __init__(self) -> None:
        self.available_models = [ModelChoice("gemini-4-neon", "Gemini 4 Neon")]
        self.available_efforts = ["low", "high"]
        self.process_epoch = 1
        self.is_running = True


@pytest.mark.asyncio
async def test_per_user_locale_toggle_in_menu(tmp_path: Path) -> None:
    cfg = Settings(
        bot_token=SecretStr("123:TEST"),
        owner_id=100,
        locale="en",
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
    )
    tg = _FakeTg()
    store = SessionStore(cfg.db_path)
    policy = AccessPolicy(allowed_user_ids=frozenset({100}), admin_user_ids=frozenset({100}))
    ctrl = BridgeController(
        settings=cfg,
        client=cast(Any, tg),
        acp=cast(Any, _FakeAcp()),
        store=store,
        policy=policy,
    )

    en_text, _kb = render_main_menu(
        projects_root=cfg.projects_root,
        rec=None,
        models=[],
        is_busy=False,
        thread_id=0,
        locale="en",
    )
    assert "Antigravity · Bridge" in en_text

    assert ctrl.locale_for(100) == "en"
    cb = {
        "id": "cb-lang",
        "data": CB_NAV.encode("lang"),
        "from": {"id": 100},
        "message": {"chat": {"id": 100}, "message_id": 42},
    }
    await dispatch_callback(ctrl, cb, actor_uid=100)
    assert ctrl.locale_for(100) == "ru"
    assert tg.edits and "Antigravity · агент" in tg.edits[-1]
    assert "русский" in tg.answers[-1]
