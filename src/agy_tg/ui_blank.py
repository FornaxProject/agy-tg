"""Interactive Telegram UI screens for 'Project Blank' wizard and unassigned prompts."""

from __future__ import annotations

from typing import Any

from agy_tg.commands import PROJECT_GROUPS
from agy_tg.project_blank import BLANK_TEMPLATES, ProjectDraft, template_label
from agy_tg.tg_kit.markup import CallbackCodec, InlineKeyboardBuilder, escape_html
from agy_tg.ui_menus import (
    CB_NAV,
    GRID_BTN_LIMIT,
    back_row,
    clip_label,
    styled_btn,
)

CB_BLANK = CallbackCodec("b")
CB_UNASSIGNED = CallbackCodec("u")

REFS_PER_PAGE = 8


def render_blank_wizard(draft: ProjectDraft) -> tuple[str, dict[str, Any]]:
    """Build editable wizard card for configuring a new project blank."""
    name_val = f"<code>{escape_html(draft.group)}/{escape_html(draft.slug)}</code>"
    name_line = name_val if draft.slug else "<i>не задано (режим инкубатора)</i>"
    refs_line = (
        ", ".join(f"<code>{escape_html(r)}</code>" for r in draft.refs)
        if draft.refs
        else "<i>нет</i>"
    )
    desc_preview = clip_label(draft.description, 220) if draft.description else ""
    desc_line = escape_html(desc_preview) if desc_preview else "<i>не задано</i>"

    lines = [
        "✨ <b>Проект-бланк · новый проект</b>",
        "",
        f"📂 Группа: <code>{escape_html(draft.group)}</code>",
        f"🧱 Шаблон: <code>{escape_html(template_label(draft.template))}</code>",
        f"📝 Путь: {name_line}",
        f"📎 Референсы ({len(draft.refs)}): {refs_line}",
        f"📄 ТЗ: {desc_line}",
    ]
    if draft.awaiting_input:
        lines.extend(
            [
                "",
                "✏️ <b>Жду сообщение:</b> напиши <code>my-app — Описание</code> "
                "или просто текст ТЗ (для инкубатора).",
            ]
        )
    else:
        lines.extend(
            [
                "",
                "<i>С именем — создаст проект и запустит /init; без имени — откроет инкубатор.</i>",
            ]
        )

    kb = InlineKeyboardBuilder()
    grp_btns = [
        styled_btn(f"{'✅ ' if g == draft.group else ''}{g}", CB_BLANK.encode("grp", g))
        for g in PROJECT_GROUPS
    ]
    for i in range(0, len(grp_btns), 3):
        kb.row(*grp_btns[i : i + 3])

    tpl_btns = [
        styled_btn(f"{'✅ ' if tid == draft.template else ''}{short}", CB_BLANK.encode("tpl", tid))
        for tid, short, _full in BLANK_TEMPLATES
    ]
    for i in range(0, len(tpl_btns), 3):
        kb.row(*tpl_btns[i : i + 3])

    kb.row(
        styled_btn(f"📎 Референсы ({len(draft.refs)})", CB_BLANK.encode("refs", "all", 0)),
        styled_btn("✏️ Имя / ТЗ", CB_BLANK.encode("input")),
    )
    if draft.slug:
        kb.row(
            styled_btn("✅ Создать и /init", CB_BLANK.encode("launch"), style="success"),
            styled_btn("❌ Сброс имени", CB_BLANK.encode("clear_name")),
        )
    else:
        kb.row(styled_btn("🚀 В инкубатор", CB_BLANK.encode("launch"), style="primary"))
    kb.row(*back_row())
    return "\n".join(lines), kb.build()


def render_blank_refs_picker(
    projects: list[str],
    selected: set[str],
    *,
    group: str = "all",
    page: int = 0,
) -> tuple[str, dict[str, Any]]:
    """Build multi-select reference repository picker for the blank wizard."""
    indexed = [
        (idx, rel)
        for idx, rel in enumerate(projects)
        if group == "all" or rel.startswith(f"{group}/")
    ]
    total = len(indexed)
    pages = max(1, (total + REFS_PER_PAGE - 1) // REFS_PER_PAGE)
    safe_page = max(0, min(page, pages - 1))
    start = safe_page * REFS_PER_PAGE
    window = indexed[start : start + REFS_PER_PAGE]

    group_lbl = "Все группы" if group == "all" else f"Группа {group}"
    text = (
        f"📎 <b>Референсы для бланка</b>\n\n"
        f"Раздел: <code>{escape_html(group_lbl)}</code> ({total}) · выбрано: <b>{len(selected)}</b>"
    )

    kb = InlineKeyboardBuilder()
    present = [g for g in PROJECT_GROUPS if any(p.startswith(f"{g}/") for p in projects)]
    tabs = [("all", "Все"), *((g, g) for g in present)]
    tab_btns = [
        styled_btn(f"{'✅ ' if g == group else ''}{lbl}", CB_BLANK.encode("refs", g, 0))
        for g, lbl in tabs
    ]
    for i in range(0, len(tab_btns), 3):
        kb.row(*tab_btns[i : i + 3])

    row: list[dict[str, str]] = []
    for global_idx, rel in window:
        short = rel.split("/", 1)[1] if group != "all" and "/" in rel else rel
        prefix = "✅ " if rel in selected else ""
        cb = CB_BLANK.encode("rtog", global_idx, group, safe_page)
        row.append(styled_btn(f"{prefix}{short}", cb, limit=GRID_BTN_LIMIT))
        if len(row) == 2:
            kb.row(*row)
            row = []
    if row:
        kb.row(*row)

    if pages > 1:
        nav: list[dict[str, str]] = []
        if safe_page > 0:
            nav.append(styled_btn("◀️", CB_BLANK.encode("refs", group, safe_page - 1)))
        nav.append(
            styled_btn(f"{safe_page + 1}/{pages}", CB_BLANK.encode("refs", group, safe_page))
        )
        if safe_page + 1 < pages:
            nav.append(styled_btn("▶️", CB_BLANK.encode("refs", group, safe_page + 1)))
        kb.row(*nav)

    kb.row(
        styled_btn(f"✅ Готово ({len(selected)})", CB_BLANK.encode("open"), style="primary"),
        styled_btn("↩️ Назад", CB_NAV.encode("menu")),
    )
    return text, kb.build()


def render_unassigned_prompt(
    preview: str, *, has_photo: bool = False
) -> tuple[str, dict[str, Any]]:
    """Build mode-selection card shown when owner messages an empty chat/topic."""
    snippet = clip_label(preview.strip(), 180) if preview.strip() else ""
    if snippet and has_photo:
        quote = f"📸 <i>«{escape_html(snippet)}»</i>"
    elif snippet:
        quote = f"<i>«{escape_html(snippet)}»</i>"
    else:
        quote = "📸 <i>Фото без подписи</i>"

    text = (
        "🚀 <b>Куда направить сообщение?</b>\n\n"
        f"{quote}\n\n"
        "Выбери режим для этого чата — сообщение отправится сразу после выбора."
    )
    kb = InlineKeyboardBuilder()
    kb.row(styled_btn("💬 Просто чат", CB_UNASSIGNED.encode("chat"), style="primary"))
    kb.row(
        styled_btn("📁 Выбрать проект", CB_UNASSIGNED.encode("proj")),
        styled_btn("✨ Проект-бланк", CB_UNASSIGNED.encode("blank")),
    )
    kb.row(styled_btn("❌ Отмена", CB_UNASSIGNED.encode("drop")))
    return text, kb.build()
