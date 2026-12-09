"""Unit tests for dev/bot-identity UI menus, button width limits, styles, and dates."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agy_tg.acp_types import ModelChoice
from agy_tg.quota import QuotaRow, format_quota_html
from agy_tg.store import SessionRecord
from agy_tg.ui_menus import (
    CB_NAV,
    GRID_BTN_LIMIT,
    LIST_BTN_LIMIT,
    render_close_confirm,
    render_main_menu,
    render_quota_screen,
)
from agy_tg.ui_pickers import (
    render_efforts_screen,
    render_models_screen,
    render_projects_screen,
    render_sessions_screen,
)


def _sample_record(sid: str = "sid-1", cwd: str = "/proj/infra/agy-tg") -> SessionRecord:
    return SessionRecord(
        chat_id=100,
        thread_id=42,
        session_id=sid,
        cwd=cwd,
        extra_dirs=(),
        model="gemini-4-neon",
        effort="high",
        title="infra/agy-tg",
        updated_at="2026-12-06T00:00:00+00:00",
    )


def _assert_button_limits(kb: dict[str, Any]) -> None:
    for row in kb["inline_keyboard"]:
        limit = LIST_BTN_LIMIT if len(row) == 1 else GRID_BTN_LIMIT
        for btn in row:
            assert len(btn["text"]) <= limit, f"Button too long ({len(btn['text'])}>{limit}): {btn}"
            assert len(btn["callback_data"].encode("utf-8")) <= 64


def test_main_menu_styles_and_states() -> None:
    models = [ModelChoice("gemini-4-neon", "Gemini 4 Neon")]
    text_idle, kb_idle = render_main_menu(
        projects_root=Path("/proj"),
        rec=None,
        models=models,
        is_busy=False,
        thread_id=0,
    )
    assert "Antigravity · Bridge" in text_idle
    assert kb_idle["inline_keyboard"][0][0]["style"] == "primary"
    _assert_button_limits(kb_idle)

    text_active, kb_active = render_main_menu(
        projects_root=Path("/proj"),
        rec=_sample_record(),
        models=models,
        is_busy=True,
        thread_id=42,
        stop_cb="x:100:42",
    )
    assert "Topic #42" in text_active
    assert kb_active["inline_keyboard"][0][0]["style"] == "danger"
    assert kb_active["inline_keyboard"][-1][-1]["style"] == "danger"
    assert any(
        b["callback_data"] == CB_NAV.encode("agent_start")
        for row in kb_active["inline_keyboard"]
        for b in row
    )
    _assert_button_limits(kb_active)


def test_projects_pagination_and_group_filter() -> None:
    projects = [f"oss/very-long-project-name-{i:02d}" for i in range(25)] + [
        f"infra/service-{i:02d}" for i in range(10)
    ]
    _, kb_p0 = render_projects_screen(projects, group="all", page=0)
    _, kb_p4 = render_projects_screen(projects, group="all", page=4)
    _assert_button_limits(kb_p0)
    _assert_button_limits(kb_p4)
    nav_texts = [b["text"] for row in kb_p0["inline_keyboard"] for b in row]
    assert "▶️" in nav_texts
    assert "1/5" in nav_texts
    assert "↩️ Back" in nav_texts

    text_infra, kb_infra = render_projects_screen(projects, group="infra", page=0)
    assert "Group infra" in text_infra
    assert "(10)" in text_infra
    _assert_button_limits(kb_infra)


def test_models_efforts_sessions_close_and_quota_screens() -> None:
    models = [
        ModelChoice("gemini-4-neon", "Gemini 4 Neon (High)"),
        ModelChoice("claude-sonnet-5-5", "Claude Sonnet 5.5 (Thinking Extended Preview)"),
    ]
    _, kb_m = render_models_screen(models, "gemini-4-neon", "high")
    _assert_button_limits(kb_m)
    assert kb_m["inline_keyboard"][0][0]["text"].startswith("✅ ")

    _, kb_e = render_efforts_screen(["low", "medium", "high", "xhigh", "max"], "g4", "high")
    _assert_button_limits(kb_e)

    recs = [
        _sample_record(f"sid-{i}", f"/proj/oss/very-long-repository-name-{i}") for i in range(8)
    ]
    text_s, kb_s = render_sessions_screen(Path("/proj"), recs, recs[0], page=0)
    assert "📋 <b>Recent sessions</b>" in text_s
    _assert_button_limits(kb_s)
    assert not kb_s["inline_keyboard"][0][0]["text"].startswith("↩️")

    _, kb_close = render_close_confirm("infra/agy-tg")
    assert kb_close["inline_keyboard"][0][0]["style"] == "danger"
    _assert_button_limits(kb_close)

    now = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
    rows = [
        QuotaRow("Gemini", "Five Hour", 80, "2026-12-06T12:30:00Z"),
        QuotaRow("Gemini", "Weekly", 20, "2026-12-07T08:15:00Z"),
        QuotaRow("Claude", "Weekly", 10, "2027-01-02T05:00:00Z"),
    ]
    q_text, q_kb = render_quota_screen(rows, now=now, tz_name="Europe/Moscow", locale="ru")
    assert "сегодня 15:30" in q_text
    assert "завтра 11:15" in q_text
    assert "02.01.2027 08:00" in q_text
    assert q_kb["inline_keyboard"][0][0]["style"] == "primary"
    _assert_button_limits(q_kb)
    assert "Обновлено в 13:00" in format_quota_html(
        rows, now=now, tz_name="Europe/Moscow", locale="ru"
    )
    q_en = format_quota_html(rows, now=now, tz_name="UTC", locale="en")
    assert "today 12:30" in q_en and "Updated at 10:00" in q_en
