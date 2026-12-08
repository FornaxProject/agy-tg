"""Paginated project, model, reasoning effort, and session picker screens."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agy_tg.acp_types import ModelChoice
from agy_tg.store import SessionRecord
from agy_tg.tg_kit.markup import InlineKeyboardBuilder, escape_html
from agy_tg.ui_menus import (
    CB_EFFORT,
    CB_MODEL,
    CB_NAV,
    CB_PROJECT,
    CB_RESUME,
    GRID_BTN_LIMIT,
    LIST_BTN_LIMIT,
    back_row,
    resolve_model_name,
    session_display_label,
    styled_btn,
)

PROJECTS_PER_PAGE = 8
SESSIONS_PER_PAGE = 6


def render_projects_screen(
    projects: list[str], *, group: str = "all", page: int = 0
) -> tuple[str, dict[str, Any]]:
    """Build paginated project picker with group filter tabs."""
    indexed = [
        (idx, rel)
        for idx, rel in enumerate(projects)
        if group == "all" or rel.startswith(f"{group}/")
    ]
    total = len(indexed)
    pages = max(1, (total + PROJECTS_PER_PAGE - 1) // PROJECTS_PER_PAGE)
    safe_page = max(0, min(page, pages - 1))
    start = safe_page * PROJECTS_PER_PAGE
    window = indexed[start : start + PROJECTS_PER_PAGE]

    group_lbl = "Все группы" if group == "all" else f"Группа {group}"
    text = (
        f"📁 <b>Выбор проекта</b>\n\n"
        f"Раздел: <code>{escape_html(group_lbl)}</code> ({total})\n\n"
        "<i>Или вручную: /new infra/app ref:dev/kit</i>"
    )

    kb = InlineKeyboardBuilder()
    kb.row(
        styled_btn("💬 Просто чат", CB_NAV.encode("chat")),
        styled_btn("✨ Проект-бланк", CB_NAV.encode("blank"), style="primary"),
    )
    present_groups = sorted({p.split("/", 1)[0] for p in projects if "/" in p})
    tabs = [("all", "Все"), *((g, g) for g in present_groups)]
    tab_btns = [
        styled_btn(f"{'✅ ' if g == group else ''}{lbl}", CB_NAV.encode("proj", g, 0))
        for g, lbl in tabs
    ]
    for i in range(0, len(tab_btns), 3):
        kb.row(*tab_btns[i : i + 3])

    row: list[dict[str, str]] = []
    for global_idx, rel in window:
        caption = rel.split("/", 1)[1] if group != "all" and "/" in rel else rel
        row.append(styled_btn(caption, CB_PROJECT.encode(global_idx), limit=GRID_BTN_LIMIT))
        if len(row) == 2:
            kb.row(*row)
            row = []
    if row:
        kb.row(*row)

    if pages > 1:
        nav: list[dict[str, str]] = []
        if safe_page > 0:
            nav.append(styled_btn("◀️", CB_NAV.encode("proj", group, safe_page - 1)))
        nav.append(styled_btn(f"{safe_page + 1}/{pages}", CB_NAV.encode("proj", group, safe_page)))
        if safe_page + 1 < pages:
            nav.append(styled_btn("▶️", CB_NAV.encode("proj", group, safe_page + 1)))
        kb.row(*nav)

    kb.row(*back_row())
    return text, kb.build()


def render_models_screen(
    models: list[ModelChoice], current: str, effort: str
) -> tuple[str, dict[str, Any]]:
    """Build single-column model picker (up to 40 chars per button)."""
    cur_name = resolve_model_name(current, models)
    text = (
        f"🧠 <b>Выбор модели</b>\n\n"
        f"Текущая: <code>{escape_html(cur_name)}</code> · <code>{escape_html(effort)}</code>"
    )
    kb = InlineKeyboardBuilder()
    for idx, choice in enumerate(models):
        prefix = "✅ " if choice.id == current else ""
        kb.row(styled_btn(f"{prefix}{choice.name}", CB_MODEL.encode(idx), limit=LIST_BTN_LIMIT))
    kb.row(
        styled_btn("⚡ Мышление", CB_NAV.encode("effort")),
        styled_btn("↩️ Назад", CB_NAV.encode("menu")),
    )
    return text, kb.build()


def render_efforts_screen(
    efforts: list[str], current_model: str, current_effort: str
) -> tuple[str, dict[str, Any]]:
    """Build reasoning effort picker."""
    text = (
        f"⚡ <b>Уровень мышления</b>\n\n"
        f"Модель: <code>{escape_html(current_model)}</code>\n"
        f"Текущий: <code>{escape_html(current_effort)}</code>"
    )
    kb = InlineKeyboardBuilder()
    btns = [
        styled_btn(f"{'✅ ' if e == current_effort else ''}{e}", CB_EFFORT.encode(e))
        for e in efforts
    ]
    for i in range(0, len(btns), 3):
        kb.row(*btns[i : i + 3])
    kb.row(
        styled_btn("🧠 Модель", CB_NAV.encode("model")),
        styled_btn("↩️ Назад", CB_NAV.encode("menu")),
    )
    return text, kb.build()


def render_sessions_screen(
    projects_root: Path,
    recent: list[SessionRecord],
    current: SessionRecord | None,
    *,
    page: int = 0,
    hot_sessions: frozenset[str] | set[str] = frozenset(),
    is_owner: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Build paginated recent sessions switcher."""
    kb = InlineKeyboardBuilder()
    if not recent:
        text = "📋 <b>Сессии</b>\n\nСохранённых сессий пока нет."
        if is_owner:
            kb.row(
                styled_btn("🆕 Выбрать проект", CB_NAV.encode("proj", "all", 0), style="primary")
            )
        else:
            kb.row(styled_btn("💬 Начать чат", CB_NAV.encode("chat"), style="primary"))
        kb.row(*back_row())
        return text, kb.build()

    pages = max(1, (len(recent) + SESSIONS_PER_PAGE - 1) // SESSIONS_PER_PAGE)
    safe_page = max(0, min(page, pages - 1))
    start = safe_page * SESSIONS_PER_PAGE
    window = recent[start : start + SESSIONS_PER_PAGE]

    lines = ["📋 <b>Последние сессии</b>", ""]
    for idx, rec in enumerate(window, start=start + 1):
        is_cur = current is not None and current.session_id == rec.session_id
        is_hot = rec.session_id in hot_sessions
        mark = ("✅ " if is_cur else "") + ("🟢 " if is_hot else "")
        label = f"{session_display_label(projects_root, rec)} · {rec.model}"
        lines.append(f"{mark}<b>{idx}.</b> <code>{escape_html(label)}</code>")
        btn_label = f"{mark}{label}"
        kb.row(styled_btn(btn_label, CB_RESUME.encode(rec.session_id[:36]), limit=LIST_BTN_LIMIT))

    if pages > 1:
        nav: list[dict[str, str]] = []
        if safe_page > 0:
            nav.append(styled_btn("◀️", CB_NAV.encode("sess", safe_page - 1)))
        nav.append(styled_btn(f"{safe_page + 1}/{pages}", CB_NAV.encode("sess", safe_page)))
        if safe_page + 1 < pages:
            nav.append(styled_btn("▶️", CB_NAV.encode("sess", safe_page + 1)))
        kb.row(*nav)

    kb.row(*back_row())
    return "\n".join(lines), kb.build()
