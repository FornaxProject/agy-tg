"""Telegram UI screens for multi-host execution backend switching and status."""

from __future__ import annotations

from typing import Any

from agy_tg.host_registry import HostBackend
from agy_tg.i18n import t
from agy_tg.tg_kit.markup import CallbackCodec, InlineKeyboardBuilder, escape_html
from agy_tg.ui_menus import CB_NAV, LIST_BTN_LIMIT, back_row, styled_btn

CB_HOST = CallbackCodec("h")


def render_hosts_screen(
    backends: list[HostBackend],
    *,
    active_host_id: str,
    active_counts: dict[str, int],
    return_to: str = "menu",
    locale: str = "en",
) -> tuple[str, dict[str, Any]]:
    """Build host status overview and selection keyboard for the bot owner."""
    active_label = next(
        (b.display_label for b in backends if b.host_id == active_host_id),
        active_host_id,
    )
    lines = [
        t("hosts.title", locale=locale),
        "",
        t("hosts.active_line", locale=locale, host=escape_html(active_label)),
        "",
    ]
    for backend in backends:
        backend.pool.sync_epoch()
        is_sel = backend.host_id == active_host_id
        sel_mark = "✅ " if is_sel else "• "
        status_lbl = t(
            "hosts.status_online" if backend.health.online else "hosts.status_offline",
            locale=locale,
        )
        live_workers = len(backend.pool.loaded_sessions)
        cap = backend.config.max_live_workers
        running = active_counts.get(backend.host_id, 0)
        stats = [
            status_lbl,
            t("hosts.workers_stat", locale=locale, live=live_workers, cap=cap),
        ]
        if running > 0:
            stats.append(t("hosts.active_turns_stat", locale=locale, count=running))
        if backend.health.agy_version:
            stats.append(f"<code>{escape_html(backend.health.agy_version)}</code>")
        lines.append(
            f"{sel_mark}<b>{escape_html(backend.display_label)}</b> "
            f"(<code>{escape_html(backend.host_id)}</code>) — {' · '.join(stats)}"
        )
        if not backend.health.online and backend.health.error:
            lines.append(f"   <i>{escape_html(backend.health.error[:100])}</i>")

    lines.append("")
    if len(backends) <= 1:
        lines.append(t("hosts.single_note", locale=locale))
    else:
        lines.append(t("hosts.switch_hint", locale=locale))

    kb = InlineKeyboardBuilder()
    for backend in backends:
        icon = "🟢" if backend.health.online else "🔴"
        mark = "✅ " if backend.host_id == active_host_id else ""
        caption = f"{mark}{icon} {backend.display_label}"
        kb.row(
            styled_btn(
                caption,
                CB_HOST.encode("set", backend.host_id, return_to),
                limit=LIST_BTN_LIMIT,
            )
        )
    kb.row(
        styled_btn(t("menu.just_chat", locale=locale), CB_NAV.encode("chat")),
        styled_btn(t("menu.pick_project", locale=locale), CB_NAV.encode("proj", "all", 0)),
    )
    kb.row(
        styled_btn(t("menu.refresh", locale=locale), CB_HOST.encode("ref", return_to)),
        styled_btn(t("hosts.btn_reload", locale=locale), CB_HOST.encode("reload", return_to)),
    )
    kb.row(*back_row(locale=locale))
    return "\n".join(lines), kb.build()
