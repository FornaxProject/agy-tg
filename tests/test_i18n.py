"""i18n parity gate, hardcoded-Cyrillic guard, and full EN/RU screen rendering tests."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import SecretStr

from agy_tg.acp_types import ModelChoice, system_append_for_mode
from agy_tg.admin_ui import (
    render_access_menu,
    render_auth_alert,
    render_oauth_menu,
    render_oauth_prompt,
    render_users_list,
)
from agy_tg.artifacts import ArtifactInfo, render_artifact_card, render_artifacts_screen
from agy_tg.callbacks import dispatch_callback
from agy_tg.commands import help_html, owner_commands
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
from agy_tg.markdown_html import md_to_tg_html
from agy_tg.project_blank import ProjectDraft
from agy_tg.questions import QuestionItem, QuestionSession, render_question_screen
from agy_tg.quota import QuotaRow, format_quota_html
from agy_tg.render import render_status_html, stop_keyboard
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.ui_blank import render_blank_refs_picker, render_blank_wizard, render_unassigned_prompt
from agy_tg.ui_menus import CB_NAV, render_close_confirm, render_main_menu
from agy_tg.ui_pickers import (
    render_efforts_screen,
    render_models_screen,
    render_projects_screen,
    render_sessions_screen,
)

_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_ALLOWED_BILINGUAL_PROMPT_FILES: frozenset[str] = frozenset({"acp_types.py", "project_blank.py"})


def test_i18n_catalog_parity_and_placeholders() -> None:
    en_keys = list_locale_keys("en")
    assert len(en_keys) >= 180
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


def test_no_hardcoded_cyrillic_ui_strings_in_src() -> None:
    src_root = Path(__file__).resolve().parents[1] / "src" / "agy_tg"
    offenders: list[str] = []
    for path in sorted(src_root.rglob("*.py")):
        if path.name in _ALLOWED_BILINGUAL_PROMPT_FILES:
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if _CYRILLIC_RE.search(line):
                offenders.append(f"{path.name}:{lineno}: {stripped[:100]}")
    assert not offenders, "Hardcoded Cyrillic UI strings found:\n" + "\n".join(offenders)


def test_normalize_locale_and_system_prompt() -> None:
    assert normalize_locale("ru-RU") == "ru"
    assert normalize_locale("en_US") == "en"
    assert normalize_locale("fr", default="en") == "en"
    assert "English" in system_append_for_mode("project", locale="en")
    assert "Russian" in system_append_for_mode("project", locale="ru")
    assert t("menu.stop", locale="en") == "🚫 Stop"
    assert t("menu.stop", locale="ru") == "🚫 Стоп"


def test_all_secondary_screens_render_in_both_locales(tmp_path: Path) -> None:
    models = [ModelChoice("gemini-4-neon", "Gemini 4 Neon")]
    draft = ProjectDraft(group="oss", template="empty", refs=["oss/agy-tg"])
    art = ArtifactInfo(path=tmp_path / "plan.md", name="plan.md", size=2048, request_feedback=True)
    qs = QuestionSession(items=(QuestionItem("Target?", ("A", "B")),))
    now = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
    rows = [QuotaRow("Gemini", "Five Hour", 80, "2026-12-09T12:00:00Z")]

    en_outputs = [
        render_projects_screen(["oss/agy-tg"], locale="en")[0],
        render_models_screen(models, "gemini-4-neon", "high", locale="en")[0],
        render_efforts_screen(["low", "high"], "gemini-4-neon", "high", locale="en")[0],
        render_sessions_screen(tmp_path, [], None, locale="en")[0],
        render_blank_wizard(draft, locale="en")[0],
        render_blank_refs_picker(["oss/agy-tg"], {"oss/agy-tg"}, locale="en")[0],
        render_unassigned_prompt("hello", locale="en")[0],
        render_access_menu([], guest_enabled=True, locale="en")[0],
        render_users_list([], locale="en")[0],
        render_oauth_menu(admin_ok=True, guest_ok=False, guest_enabled=True, locale="en")[0],
        render_oauth_prompt("admin", "https://accounts.google.com/o/oauth2", locale="en")[0],
        render_auth_alert("admin", locale="en")[0],
        render_artifacts_screen([art], locale="en")[0],
        render_artifact_card(art, 0, locale="en")[0],
        render_question_screen(qs, locale="en")[0],
        format_quota_html(rows, now=now, tz_name="UTC", locale="en"),
        render_close_confirm("oss/agy-tg", locale="en")[0],
        render_status_html(
            project_label="oss/agy-tg",
            model="g4",
            effort="high",
            elapsed_sec=1.0,
            steps=[],
            preview="",
            locale="en",
        ),
        stop_keyboard("x:1:0", locale="en")["inline_keyboard"][0][0]["text"],
        md_to_tg_html("> [!NOTE]\n> ok", locale="en"),
        help_html(is_guest=False, locale="en"),
        help_html(is_guest=True, locale="en"),
        owner_commands("en")[0]["description"],
    ]
    for rendered in en_outputs:
        assert not _CYRILLIC_RE.search(rendered), f"Cyrillic leaked into EN screen: {rendered}"

    ru_outputs = [
        render_projects_screen(["oss/agy-tg"], locale="ru")[0],
        render_models_screen(models, "gemini-4-neon", "high", locale="ru")[0],
        render_efforts_screen(["low", "high"], "gemini-4-neon", "high", locale="ru")[0],
        render_sessions_screen(tmp_path, [], None, locale="ru")[0],
        render_blank_wizard(draft, locale="ru")[0],
        render_access_menu([], guest_enabled=True, locale="ru")[0],
        render_oauth_menu(admin_ok=True, guest_ok=False, guest_enabled=True, locale="ru")[0],
        render_artifacts_screen([art], locale="ru")[0],
        render_artifact_card(art, 0, locale="ru")[0],
        render_question_screen(qs, locale="ru")[0],
        format_quota_html(rows, now=now, tz_name="Europe/Moscow", locale="ru"),
        render_close_confirm("oss/agy-tg", locale="ru")[0],
        help_html(is_guest=False, locale="ru"),
        owner_commands("ru")[0]["description"],
    ]
    for rendered in ru_outputs:
        assert _CYRILLIC_RE.search(rendered), f"Expected Russian text in RU screen: {rendered}"


class _FakeTg:
    def __init__(self) -> None:
        self.edits: list[str] = []
        self.answers: list[str] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call_method(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        self.calls.append((method, payload or {}))
        if method == "editMessageText" and payload and isinstance(payload.get("text"), str):
            self.edits.append(payload["text"])
        return {"message_id": 1}

    async def edit_message_text(
        self, chat_id: int, message_id: int, text: str, **kwargs: Any
    ) -> Any:
        _ = (chat_id, message_id, kwargs)
        self.edits.append(text)
        return {"message_id": message_id}

    async def answer_callback_query(
        self, callback_query_id: str, *, text: str = "", show_alert: bool = False
    ) -> Any:
        _ = (callback_query_id, show_alert)
        self.answers.append(text)
        return True


class _FakeAcp:
    def __init__(self) -> None:
        self.available_models = [ModelChoice("gemini-4-neon", "Gemini 4 Neon")]
        self.available_efforts = ["low", "high"]
        self.process_epoch = 1
        self.is_running = True


@pytest.mark.asyncio
async def test_per_user_locale_toggle_updates_menu_reply_bar_and_commands(tmp_path: Path) -> None:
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
    reply_sends = [
        p for m, p in tg.calls if m == "sendMessage" and "keyboard" in p.get("reply_markup", {})
    ]
    assert reply_sends and reply_sends[-1]["reply_markup"]["keyboard"][0][0]["text"] == "☰ Меню"
    cmd_calls = [p for m, p in tg.calls if m == "setMyCommands"]
    assert cmd_calls and cmd_calls[-1]["commands"][0]["description"] == "Главное меню"
    store.close()
