"""Owner-only system health dashboard (`/status`) with runtime, host, guest, and voice metrics."""

from __future__ import annotations

import contextlib
import resource
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agy_tg import __version__
from agy_tg.i18n import t
from agy_tg.tg_kit.markup import InlineKeyboardBuilder, escape_html
from agy_tg.ui_hosts import CB_HOST
from agy_tg.ui_menus import CB_NAV, back_row, styled_btn
from agy_tg.updater_ui import CB_UPD
from agy_tg.version import normalize_tag

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController


def read_process_rss_mb() -> float:
    """Return current process RSS memory in MiB using stdlib only (Linux /proc + POSIX fallback)."""
    proc_status = Path("/proc/self/status")
    if proc_status.is_file():
        with contextlib.suppress(OSError):
            for line in proc_status.read_text(encoding="utf-8").splitlines():
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        return round(int(parts[1]) / 1024.0, 1)
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    divisor = (1024.0 * 1024.0) if sys.platform == "darwin" else 1024.0
    return round(usage / divisor, 1)


def format_uptime(seconds: float) -> str:
    """Format elapsed seconds compactly (e.g. `2d 4h`, `3h 12m`, `45s`)."""
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {mins}m"
    if mins > 0:
        return f"{mins}m {secs}s"
    return f"{secs}s"


def build_status_screen(
    ctrl: BridgeController, *, user_id: int | None = None
) -> tuple[str, dict[str, Any]]:
    """Build owner-only `/status` health card and navigation keyboard."""
    loc = ctrl.locale_for(user_id)
    ver_lbl = escape_html(normalize_tag(__version__))
    upd_tag = ctrl.available_update_tag()
    upd_suffix = (
        f" · 🆕 <code>{escape_html(upd_tag)}</code>"
        if upd_tag
        else f" · {t('status.up_to_date_badge', locale=loc)}"
    )
    uptime = format_uptime(time.monotonic() - ctrl.started_monotonic)
    rss_mb = read_process_rss_mb()
    active_total = ctrl.total_active_tasks()

    lines = [
        f"{t('status.title', locale=loc)} · <code>{ver_lbl}</code>{upd_suffix}",
        "",
        t(
            "status.runtime_row",
            locale=loc,
            uptime=escape_html(uptime),
            ram=f"{rss_mb:.1f}",
            active=active_total,
        ),
        "",
        t("status.hosts_header", locale=loc),
    ]
    for backend in ctrl.hosts.all_hosts():
        backend.pool.sync_epoch()
        icon = "🟢" if backend.health.online else "🔴"
        live = len(backend.pool.loaded_sessions)
        cap = backend.config.max_live_workers
        running = ctrl.active_turn_count(backend.host_id)
        meta: list[str] = [t("hosts.workers_stat", locale=loc, live=live, cap=cap)]
        if running > 0:
            meta.append(t("hosts.active_turns_stat", locale=loc, count=running))
        if backend.health.latency_ms is not None and not backend.is_local:
            meta.append(f"{backend.health.latency_ms:.0f}ms")
        if backend.health.agy_version:
            meta.append(f"<code>{escape_html(backend.health.agy_version)}</code>")
        lines.append(f"{icon} <b>{escape_html(backend.display_label)}</b> — {' · '.join(meta)}")

    lines.append("")
    if ctrl.cfg.guest_enabled:
        guest_state = t(
            "status.guest_running"
            if (ctrl.guest_acp is not None and ctrl.guest_acp.is_running)
            else "status.guest_idle",
            locale=loc,
        )
        guests = sum(1 for u in ctrl.user_store.list_users() if u.role == "guest")
        lines.append(t("status.guest_row", locale=loc, state=guest_state, count=guests))
    else:
        lines.append(t("status.guest_disabled", locale=loc))

    if not ctrl.cfg.voice_enabled:
        voice_state = t("status.voice_disabled", locale=loc)
    elif not ctrl.voice.is_available():
        voice_state = t("status.voice_unavailable", locale=loc)
    elif ctrl.voice.is_loaded:
        voice_state = t("status.voice_loaded", locale=loc, model=escape_html(ctrl.cfg.voice_model))
    else:
        voice_state = t("status.voice_standby", locale=loc, model=escape_html(ctrl.cfg.voice_model))
    lines.append(t("status.voice_row", locale=loc, state=voice_state))

    kb = InlineKeyboardBuilder()
    kb.row(
        styled_btn(t("menu.refresh", locale=loc), CB_NAV.encode("status")),
        styled_btn(t("status.btn_hosts", locale=loc), CB_HOST.encode("menu")),
    )
    kb.row(
        styled_btn(t("menu.quotas", locale=loc), CB_NAV.encode("quota")),
        styled_btn(
            t("update.btn_panel_new", locale=loc, tag=upd_tag)
            if upd_tag
            else t("update.btn_panel", locale=loc),
            CB_UPD.encode("menu"),
            style="primary" if upd_tag else None,
        ),
    )
    kb.row(*back_row(locale=loc))
    return "\n".join(lines), kb.build()
