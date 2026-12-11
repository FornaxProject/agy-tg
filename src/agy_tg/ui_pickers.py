"""Paginated project, model, reasoning effort, and session picker screens."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agy_tg.acp_types import ModelChoice
from agy_tg.i18n import t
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


def _group_cb_token(group: str, present_groups: list[str]) -> str:
    """Return a Telegram-safe callback token for a project group name."""
    if group == "all":
        return "all"
    if ":" not in group and not group.startswith("#") and len(group.encode("utf-8")) <= 40:
        return group
    if group in present_groups:
        return f"#{present_groups.index(group)}"
    return "all"


def render_projects_screen(
    projects: list[str],
    *,
    group: str = "all",
    page: int = 0,
    host_label: str = "",
    host_online: bool = True,
    host_cb: str | None = None,
    locale: str = "en",
) -> tuple[str, dict[str, Any]]:
    """Build paginated project picker with group filter tabs."""
    present_groups = sorted({p.split("/", 1)[0] for p in projects if "/" in p})
    resolved_group = group
    if group.startswith("#") and group[1:].isdigit():
        g_idx = int(group[1:])
        resolved_group = present_groups[g_idx] if 0 <= g_idx < len(present_groups) else "all"
    indexed = [
        (idx, rel)
        for idx, rel in enumerate(projects)
        if resolved_group == "all" or rel.startswith(f"{resolved_group}/")
    ]
    total = len(indexed)
    pages = max(1, (total + PROJECTS_PER_PAGE - 1) // PROJECTS_PER_PAGE)
    safe_page = max(0, min(page, pages - 1))
    start = safe_page * PROJECTS_PER_PAGE
    window = indexed[start : start + PROJECTS_PER_PAGE]

    group_lbl = (
        t("pickers.all_groups", locale=locale)
        if resolved_group == "all"
        else t("pickers.group_named", locale=locale, group=resolved_group)
    )
    section_line = t(
        "pickers.projects_section", locale=locale, group=escape_html(group_lbl), total=total
    )
    header_parts = [t("pickers.projects_title", locale=locale)]
    if host_label:
        header_parts.append(t("menu.host_row", locale=locale, host=escape_html(host_label)))
        if not host_online:
            header_parts.append(
                t("hosts.offline_projects_banner", locale=locale, host=escape_html(host_label))
            )
    text = (
        "\n".join(header_parts)
        + f"\n\n{section_line}\n\n"
        + f"{t('pickers.projects_manual_hint', locale=locale)}"
    )

    kb = InlineKeyboardBuilder()
    if host_cb is not None and host_label:
        kb.row(
            styled_btn(
                t("hosts.btn_switch_host", locale=locale, host=host_label),
                host_cb,
                limit=LIST_BTN_LIMIT,
            )
        )
    kb.row(
        styled_btn(t("menu.just_chat", locale=locale), CB_NAV.encode("chat")),
        styled_btn(t("menu.blank_project", locale=locale), CB_NAV.encode("blank"), style="primary"),
    )
    tabs = [("all", t("pickers.all_tab", locale=locale)), *((g, g) for g in present_groups)]
    tab_btns = [
        styled_btn(
            f"{'✅ ' if g == resolved_group else ''}{lbl}",
            CB_NAV.encode("proj", _group_cb_token(g, present_groups), 0),
        )
        for g, lbl in tabs
    ]
    for i in range(0, len(tab_btns), 3):
        kb.row(*tab_btns[i : i + 3])

    row: list[dict[str, str]] = []
    for global_idx, rel in window:
        caption = rel.split("/", 1)[1] if resolved_group != "all" and "/" in rel else rel
        row.append(styled_btn(caption, CB_PROJECT.encode(global_idx), limit=GRID_BTN_LIMIT))
        if len(row) == 2:
            kb.row(*row)
            row = []
    if row:
        kb.row(*row)

    if pages > 1:
        g_tok = _group_cb_token(resolved_group, present_groups)
        nav: list[dict[str, str]] = []
        if safe_page > 0:
            nav.append(styled_btn("◀️", CB_NAV.encode("proj", g_tok, safe_page - 1)))
        nav.append(styled_btn(f"{safe_page + 1}/{pages}", CB_NAV.encode("proj", g_tok, safe_page)))
        if safe_page + 1 < pages:
            nav.append(styled_btn("▶️", CB_NAV.encode("proj", g_tok, safe_page + 1)))
        kb.row(*nav)

    kb.row(*back_row(locale=locale))
    return text, kb.build()


def render_models_screen(
    models: list[ModelChoice], current: str, effort: str, *, locale: str = "en"
) -> tuple[str, dict[str, Any]]:
    """Build single-column model picker (up to 40 chars per button)."""
    cur_name = resolve_model_name(current, models)
    current_line = t(
        "pickers.models_current",
        locale=locale,
        model=escape_html(cur_name),
        effort=escape_html(effort),
    )
    text = f"{t('pickers.models_title', locale=locale)}\n\n{current_line}"
    kb = InlineKeyboardBuilder()
    for idx, choice in enumerate(models):
        prefix = "✅ " if choice.id == current else ""
        kb.row(styled_btn(f"{prefix}{choice.name}", CB_MODEL.encode(idx), limit=LIST_BTN_LIMIT))
    kb.row(
        styled_btn(t("menu.effort_btn", locale=locale), CB_NAV.encode("effort")),
        styled_btn(t("menu.back", locale=locale), CB_NAV.encode("menu")),
    )
    return text, kb.build()


def render_efforts_screen(
    efforts: list[str], current_model: str, current_effort: str, *, locale: str = "en"
) -> tuple[str, dict[str, Any]]:
    """Build reasoning effort picker."""
    text = (
        f"{t('pickers.efforts_title', locale=locale)}\n\n"
        f"{t('pickers.efforts_model', locale=locale, model=escape_html(current_model))}\n"
        f"{t('pickers.efforts_current', locale=locale, effort=escape_html(current_effort))}"
    )
    kb = InlineKeyboardBuilder()
    btns = [
        styled_btn(f"{'✅ ' if e == current_effort else ''}{e}", CB_EFFORT.encode(e))
        for e in efforts
    ]
    for i in range(0, len(btns), 3):
        kb.row(*btns[i : i + 3])
    kb.row(
        styled_btn(t("menu.model_btn", locale=locale), CB_NAV.encode("model")),
        styled_btn(t("menu.back", locale=locale), CB_NAV.encode("menu")),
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
    host_labels: dict[str, str] | None = None,
    projects_roots: dict[str, Path] | None = None,
    locale: str = "en",
) -> tuple[str, dict[str, Any]]:
    """Build paginated recent sessions switcher."""
    kb = InlineKeyboardBuilder()
    if not recent:
        text = t("pickers.sessions_empty", locale=locale)
        if is_owner:
            kb.row(
                styled_btn(
                    t("pickers.pick_project_new", locale=locale),
                    CB_NAV.encode("proj", "all", 0),
                    style="primary",
                )
            )
        else:
            kb.row(
                styled_btn(
                    t("menu.start_chat", locale=locale), CB_NAV.encode("chat"), style="primary"
                )
            )
        kb.row(*back_row(locale=locale))
        return text, kb.build()

    pages = max(1, (len(recent) + SESSIONS_PER_PAGE - 1) // SESSIONS_PER_PAGE)
    safe_page = max(0, min(page, pages - 1))
    start = safe_page * SESSIONS_PER_PAGE
    window = recent[start : start + SESSIONS_PER_PAGE]

    lines = [t("pickers.sessions_title", locale=locale), ""]
    for idx, rec in enumerate(window, start=start + 1):
        is_cur = current is not None and current.session_id == rec.session_id
        is_hot = rec.session_id in hot_sessions
        mark = ("✅ " if is_cur else "") + ("🟢 " if is_hot else "")
        rec_root = (
            projects_roots.get(rec.host_id, projects_root)
            if projects_roots is not None
            else projects_root
        )
        host_tag = ""
        if is_owner and host_labels is not None:
            host_tag = f"[{host_labels.get(rec.host_id, rec.host_id)}] "
        label = f"{host_tag}{session_display_label(rec_root, rec, locale=locale)} · {rec.model}"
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

    kb.row(*back_row(locale=locale))
    return "\n".join(lines), kb.build()
