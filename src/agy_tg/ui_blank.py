"""Interactive Telegram UI screens for 'Project Blank' wizard and unassigned prompts."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from agy_tg.commands import discover_project_groups
from agy_tg.i18n import t
from agy_tg.project_blank import BLANK_TEMPLATES, ProjectDraft, format_project_rel, template_label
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


def render_blank_wizard(
    draft: ProjectDraft, *, groups: Sequence[str] | None = None, locale: str = "en"
) -> tuple[str, dict[str, Any]]:
    """Build editable wizard card for configuring a new project blank."""
    root_lbl = t("blank.root_group", locale=locale)
    group_lbl = draft.group or root_lbl
    rel = format_project_rel(draft.group, draft.slug)
    name_val = f"<code>{escape_html(rel)}</code>"
    name_line = name_val if draft.slug else t("blank.name_unset", locale=locale)
    refs_line = (
        ", ".join(f"<code>{escape_html(r)}</code>" for r in draft.refs)
        if draft.refs
        else t("blank.none", locale=locale)
    )
    desc_preview = clip_label(draft.description, 220) if draft.description else ""
    desc_line = escape_html(desc_preview) if desc_preview else t("blank.unset", locale=locale)

    lines = [
        t("blank.title", locale=locale),
        "",
        t("blank.group_row", locale=locale, group=escape_html(group_lbl)),
        t(
            "blank.template_row",
            locale=locale,
            template=escape_html(template_label(draft.template)),
        ),
        t("blank.path_row", locale=locale, path=name_line),
        t("blank.refs_row", locale=locale, count=len(draft.refs), refs=refs_line),
        t("blank.spec_row", locale=locale, spec=desc_line),
    ]
    if draft.awaiting_input:
        lines.extend(["", t("blank.awaiting_input", locale=locale)])
    else:
        lines.extend(["", t("blank.mode_hint", locale=locale)])

    kb = InlineKeyboardBuilder()
    ordered_groups: list[str] = [""]
    for g in groups or ():
        if g and g not in ordered_groups:
            ordered_groups.append(g)
    if draft.group and draft.group not in ordered_groups:
        ordered_groups.append(draft.group)
    grp_btns = [
        styled_btn(
            f"{'✅ ' if g == draft.group else ''}{g or root_lbl}",
            CB_BLANK.encode("grp", g or "."),
        )
        for g in ordered_groups[:9]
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
        styled_btn(
            t("blank.refs_btn", locale=locale, count=len(draft.refs)),
            CB_BLANK.encode("refs", "all", 0),
        ),
        styled_btn(t("blank.input_btn", locale=locale), CB_BLANK.encode("input")),
    )
    if draft.slug:
        kb.row(
            styled_btn(
                t("blank.create_btn", locale=locale), CB_BLANK.encode("launch"), style="success"
            ),
            styled_btn(t("blank.clear_name_btn", locale=locale), CB_BLANK.encode("clear_name")),
        )
    else:
        kb.row(
            styled_btn(
                t("blank.incubator_btn", locale=locale), CB_BLANK.encode("launch"), style="primary"
            )
        )
    kb.row(*back_row(locale=locale))
    return "\n".join(lines), kb.build()


def render_blank_refs_picker(
    projects: list[str],
    selected: set[str],
    *,
    group: str = "all",
    page: int = 0,
    locale: str = "en",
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

    group_lbl = (
        t("pickers.all_groups", locale=locale)
        if group == "all"
        else t("pickers.group_named", locale=locale, group=group)
    )
    refs_section = t(
        "blank.refs_section",
        locale=locale,
        group=escape_html(group_lbl),
        total=total,
        selected=len(selected),
    )
    text = f"{t('blank.refs_title', locale=locale)}\n\n{refs_section}"

    kb = InlineKeyboardBuilder()
    present = discover_project_groups(projects)
    tabs = [("all", t("pickers.all_tab", locale=locale)), *((g, g) for g in present)]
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
        styled_btn(
            t("blank.done_btn", locale=locale, count=len(selected)),
            CB_BLANK.encode("open"),
            style="primary",
        ),
        styled_btn(t("menu.back", locale=locale), CB_NAV.encode("menu")),
    )
    return text, kb.build()


def render_unassigned_prompt(
    preview: str, *, has_photo: bool = False, locale: str = "en"
) -> tuple[str, dict[str, Any]]:
    """Build mode-selection card shown when owner messages an empty chat/topic."""
    snippet = clip_label(preview.strip(), 180) if preview.strip() else ""
    if snippet and has_photo:
        quote = f"📸 <i>«{escape_html(snippet)}»</i>"
    elif snippet:
        quote = f"<i>«{escape_html(snippet)}»</i>"
    else:
        quote = t("blank.photo_no_caption", locale=locale)

    text = (
        f"{t('blank.unassigned_title', locale=locale)}\n\n"
        f"{quote}\n\n"
        f"{t('blank.unassigned_hint', locale=locale)}"
    )
    kb = InlineKeyboardBuilder()
    kb.row(
        styled_btn(
            t("menu.just_chat", locale=locale), CB_UNASSIGNED.encode("chat"), style="primary"
        )
    )
    kb.row(
        styled_btn(t("menu.pick_project", locale=locale), CB_UNASSIGNED.encode("proj")),
        styled_btn(t("menu.blank_project", locale=locale), CB_UNASSIGNED.encode("blank")),
    )
    kb.row(styled_btn(t("common.cancel", locale=locale), CB_UNASSIGNED.encode("drop")))
    return text, kb.build()
