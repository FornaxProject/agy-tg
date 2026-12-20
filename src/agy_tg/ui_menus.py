"""Main interactive menu, persistent reply bar, quota and close confirmation screens."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from agy_tg.acp_types import ModelChoice
from agy_tg.auth import scrub_sensitive_text
from agy_tg.commands import label_cwd
from agy_tg.i18n import t
from agy_tg.quota import QuotaRow, format_quota_html
from agy_tg.quota_guard import GuestUsageSummary
from agy_tg.store import SessionRecord
from agy_tg.tg_kit.markup import CallbackCodec, InlineKeyboardBuilder, escape_html

BTN_MENU = t("reply.menu", locale="ru")
BTN_PROJECT = t("reply.project", locale="ru")
BTN_MODEL = t("reply.model", locale="ru")
BTN_QUOTA = t("reply.quota", locale="ru")


def reply_keyboard(locale: str = "en") -> dict[str, Any]:
    """Return localized 2x2 owner reply keyboard."""
    return {
        "keyboard": [
            [{"text": t("reply.menu", locale=locale)}, {"text": t("reply.project", locale=locale)}],
            [{"text": t("reply.model", locale=locale)}, {"text": t("reply.quota", locale=locale)}],
        ],
        "resize_keyboard": True,
        "is_persistent": True,
    }


def guest_reply_keyboard(locale: str = "en") -> dict[str, Any]:
    """Return localized 1x2 guest reply keyboard."""
    return {
        "keyboard": [
            [{"text": t("reply.menu", locale=locale)}, {"text": t("reply.quota", locale=locale)}]
        ],
        "resize_keyboard": True,
        "is_persistent": True,
    }


REPLY_KEYBOARD: dict[str, Any] = reply_keyboard("ru")

CB_NAV = CallbackCodec("n")
CB_PROJECT = CallbackCodec("p")
CB_MODEL = CallbackCodec("m")
CB_EFFORT = CallbackCodec("e")
CB_RESUME = CallbackCodec("r")

GRID_BTN_LIMIT = 20
LIST_BTN_LIMIT = 40


def clip_label(text: str, limit: int) -> str:
    """Truncate button caption to fit bot-identity width limits."""
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def styled_btn(
    text: str,
    cb: str,
    *,
    style: str | None = None,
    limit: int = GRID_BTN_LIMIT,
) -> dict[str, str]:
    """Create a validated inline callback button with optional Telegram Bot API style."""
    btn = InlineKeyboardBuilder.callback_button(clip_label(text, limit), cb)
    if style is not None:
        btn["style"] = style
    return btn


def back_row(*, locale: str = "en") -> list[dict[str, str]]:
    """Standard single-button navigation row returning to the main menu."""
    return [styled_btn(t("menu.back", locale=locale), CB_NAV.encode("menu"))]


def resolve_model_name(model_id: str, models: list[ModelChoice]) -> str:
    """Return human-friendly model title when available, falling back to model_id."""
    for choice in models:
        if choice.id == model_id:
            return choice.name
    return model_id


def session_display_label(projects_root: Path, rec: SessionRecord, *, locale: str = "en") -> str:
    """Return concise human label for a project, general chat, guest, or blank session."""
    if rec.mode in ("chat", "guest", "guest_shell"):
        return rec.title or t("menu.chat_label", locale=locale)
    if rec.mode == "blank":
        return t("menu.blank_label", locale=locale)
    return label_cwd(projects_root, rec.cwd)


def render_main_menu(
    *,
    projects_root: Path,
    rec: SessionRecord | None,
    models: list[ModelChoice],
    is_busy: bool,
    thread_id: int,
    stop_cb: str | None = None,
    is_owner: bool = True,
    admin_cb: str | None = None,
    is_pinned: bool = False,
    host_label: str = "",
    next_host_label: str = "",
    host_cb: str | None = None,
    locale: str = "en",
) -> tuple[str, dict[str, Any]]:
    """Build main status card and role-scoped action keyboard for a chat or topic."""
    lines = [t("menu.title", locale=locale), ""]
    if is_owner and host_label:
        if next_host_label and next_host_label != host_label:
            lines.append(
                t(
                    "menu.host_mismatch_row",
                    locale=locale,
                    host=escape_html(host_label),
                    next_host=escape_html(next_host_label),
                )
            )
        else:
            lines.append(t("menu.host_row", locale=locale, host=escape_html(host_label)))
    if rec is None:
        lines.append(t("menu.mode_unset" if is_owner else "menu.mode_guest_unset", locale=locale))
        lines.append(t("menu.status_none", locale=locale))
    else:
        model_lbl = escape_html(resolve_model_name(rec.model, models))
        effort_lbl = escape_html(rec.effort)
        status = t("menu.status_busy" if is_busy else "menu.status_ready", locale=locale)
        if rec.mode == "chat" or not is_owner:
            lines.append(t("menu.mode_chat", locale=locale))
        elif rec.mode == "blank":
            lines.append(t("menu.mode_blank", locale=locale))
        else:
            proj = escape_html(label_cwd(projects_root, rec.cwd))
            lines.append(t("menu.project_row", locale=locale, project=proj))
        lines.append(t("menu.model_row", locale=locale, model=model_lbl, effort=effort_lbl))
        if is_owner and rec.extra_dirs:
            refs = ", ".join(
                f"<code>{escape_html(label_cwd(projects_root, d))}</code>" for d in rec.extra_dirs
            )
            lines.append(t("menu.refs_row", locale=locale, refs=refs))
        lines.append(t("menu.status_row", locale=locale, status=status))

    scope_hint = (
        t("menu.scope_topic", locale=locale, thread_id=thread_id)
        if thread_id > 0
        else t("menu.scope_dm", locale=locale)
    )
    lines.extend(["", t("menu.hint", locale=locale, scope=scope_hint)])

    kb = InlineKeyboardBuilder()
    if is_busy and stop_cb is not None:
        kb.row(styled_btn(t("menu.stop", locale=locale), stop_cb, style="danger"))
    if not is_owner:
        if rec is None:
            kb.row(
                styled_btn(
                    t("menu.start_chat", locale=locale), CB_NAV.encode("chat"), style="primary"
                )
            )
            kb.row(
                styled_btn(t("menu.my_sessions", locale=locale), CB_NAV.encode("sess", 0)),
                styled_btn(t("menu.my_limit", locale=locale), CB_NAV.encode("quota")),
            )
            kb.row(
                styled_btn(t("menu.refresh", locale=locale), CB_NAV.encode("refresh")),
                styled_btn(t("menu.lang_toggle", locale=locale), CB_NAV.encode("lang")),
            )
        else:
            kb.row(
                styled_btn(
                    t("menu.new_chat", locale=locale), CB_NAV.encode("chat"), style="primary"
                ),
                styled_btn(t("menu.my_sessions", locale=locale), CB_NAV.encode("sess", 0)),
            )
            kb.row(
                styled_btn(t("menu.artifacts", locale=locale), CB_NAV.encode("art", 0)),
                styled_btn(t("menu.my_limit", locale=locale), CB_NAV.encode("quota")),
            )
            kb.row(
                styled_btn(t("menu.refresh", locale=locale), CB_NAV.encode("refresh")),
                styled_btn(t("menu.lang_toggle", locale=locale), CB_NAV.encode("lang")),
                styled_btn(
                    t("menu.close", locale=locale), CB_NAV.encode("close_ask"), style="danger"
                ),
            )
        return "\n".join(lines), kb.build()

    if rec is None:
        kb.row(
            styled_btn(t("menu.just_chat", locale=locale), CB_NAV.encode("chat"), style="primary")
        )
        kb.row(
            styled_btn(t("menu.pick_project", locale=locale), CB_NAV.encode("proj", "all", 0)),
            styled_btn(t("menu.blank_project", locale=locale), CB_NAV.encode("blank")),
        )
        if host_cb is not None:
            if next_host_label and next_host_label != host_label:
                kb.row(
                    styled_btn(
                        t("menu.switch_host_chat", locale=locale, host=next_host_label),
                        CB_NAV.encode("chat"),
                        style="primary",
                        limit=LIST_BTN_LIMIT,
                    )
                )
            kb.row(
                styled_btn(
                    t("menu.host_btn", locale=locale, host=host_label or "Host"),
                    host_cb,
                    limit=LIST_BTN_LIMIT,
                )
            )
        kb.row(
            styled_btn(t("menu.sessions", locale=locale), CB_NAV.encode("sess", 0)),
            styled_btn(t("menu.quotas", locale=locale), CB_NAV.encode("quota")),
        )
        tail_row = [
            styled_btn(t("menu.refresh", locale=locale), CB_NAV.encode("refresh")),
            styled_btn(t("menu.lang_toggle", locale=locale), CB_NAV.encode("lang")),
        ]
        if admin_cb is not None:
            tail_row.append(styled_btn(t("menu.access", locale=locale), admin_cb))
        kb.row(*tail_row)
    else:
        kb.row(
            styled_btn(
                t("menu.change_project", locale=locale),
                CB_NAV.encode("proj", "all", 0),
                style="primary",
            ),
            styled_btn(t("menu.sessions", locale=locale), CB_NAV.encode("sess", 0)),
        )
        kb.row(
            styled_btn(t("menu.model_btn", locale=locale), CB_NAV.encode("model")),
            styled_btn(t("menu.effort_btn", locale=locale), CB_NAV.encode("effort")),
        )
        if host_cb is not None:
            if next_host_label and next_host_label != host_label:
                kb.row(
                    styled_btn(
                        t("menu.switch_host_chat", locale=locale, host=next_host_label),
                        CB_NAV.encode("chat"),
                        style="primary",
                        limit=LIST_BTN_LIMIT,
                    )
                )
            kb.row(
                styled_btn(
                    t("menu.host_btn", locale=locale, host=host_label or "Host"),
                    host_cb,
                    limit=LIST_BTN_LIMIT,
                )
            )
        if rec.mode == "project":
            kb.row(
                styled_btn("📋 /plan", CB_NAV.encode("qcmd", "plan")),
                styled_btn("🔧 /fix", CB_NAV.encode("qcmd", "fix")),
                styled_btn("🔍 /audit", CB_NAV.encode("qcmd", "code-audit")),
            )
        second_action = (
            styled_btn(t("menu.agent_start", locale=locale), CB_NAV.encode("agent_start"))
            if rec.mode == "project"
            else styled_btn(t("menu.blank_project", locale=locale), CB_NAV.encode("blank"))
        )
        kb.row(
            styled_btn(t("menu.artifacts", locale=locale), CB_NAV.encode("art", 0)), second_action
        )
        pin_lbl = t("menu.unpin" if is_pinned else "menu.pin", locale=locale)
        kb.row(
            styled_btn(t("menu.quotas", locale=locale), CB_NAV.encode("quota")),
            styled_btn(pin_lbl, CB_NAV.encode("pin")),
            styled_btn(t("menu.lang_toggle", locale=locale), CB_NAV.encode("lang")),
        )
        last_row = [
            styled_btn(t("menu.refresh", locale=locale), CB_NAV.encode("refresh")),
            styled_btn(t("menu.close", locale=locale), CB_NAV.encode("close_ask"), style="danger"),
        ]
        if admin_cb is not None:
            last_row.insert(1, styled_btn(t("menu.access", locale=locale), admin_cb))
        kb.row(*last_row)
    return "\n".join(lines), kb.build()


def _append_host_tabs(
    kb: InlineKeyboardBuilder, host_tabs: list[tuple[str, str, bool]] | None
) -> None:
    if not host_tabs or len(host_tabs) <= 1:
        return
    btns = [styled_btn(f"{'✅ ' if sel else ''}{lbl}", cb) for lbl, cb, sel in host_tabs]
    for idx in range(0, len(btns), 3):
        kb.row(*btns[idx : idx + 3])


def render_quota_screen(
    rows: list[QuotaRow],
    *,
    now: datetime | None = None,
    guest_summary: GuestUsageSummary | None = None,
    tz_name: str = "UTC",
    host_label: str = "",
    host_tabs: list[tuple[str, str, bool]] | None = None,
    refresh_cb: str | None = None,
    locale: str = "en",
) -> tuple[str, dict[str, Any]]:
    """Build quota card with optional host tabs, guest summary, Refresh, and Back buttons."""
    text = format_quota_html(rows, now=now, tz_name=tz_name, locale=locale)
    if host_label:
        header = t("hosts.quota_host_header", locale=locale, host=escape_html(host_label))
        text = f"{header}\n{text}"
    if guest_summary is not None and guest_summary.entries:
        g_lines = [
            "",
            t(
                "quota.guest_summary_hdr",
                locale=locale,
                total_5h=guest_summary.total_5h_pct,
                total_7d=guest_summary.total_7d_pct,
                turns=guest_summary.total_turns,
            ),
        ]
        for entry in guest_summary.entries:
            name = escape_html(entry.display_name)
            g_lines.append(
                f"• {name}: <code>{entry.used_5h_pct:.1f}%</code> / "
                f"<code>{entry.used_7d_pct:.1f}%</code>"
            )
        text = f"{text}\n" + "\n".join(g_lines)
    kb = InlineKeyboardBuilder()
    _append_host_tabs(kb, host_tabs)
    kb.row(
        styled_btn(
            t("menu.refresh", locale=locale),
            refresh_cb or CB_NAV.encode("quota_ref"),
            style="primary",
        ),
        styled_btn(t("menu.back", locale=locale), CB_NAV.encode("menu")),
    )
    return text, kb.build()


def render_guest_quota_screen(html_text: str, *, locale: str = "en") -> tuple[str, dict[str, Any]]:
    """Build guest personal quota card with Refresh and Back buttons."""
    kb = InlineKeyboardBuilder()
    kb.row(
        styled_btn(t("menu.refresh", locale=locale), CB_NAV.encode("quota_ref"), style="primary"),
        styled_btn(t("menu.back", locale=locale), CB_NAV.encode("menu")),
    )
    return html_text, kb.build()


def render_quota_error(
    exc: Exception,
    *,
    locale: str = "en",
    is_guest: bool = False,
    host_label: str = "",
    host_tabs: list[tuple[str, str, bool]] | None = None,
    refresh_cb: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build quota error card with Retry and Back buttons."""
    if is_guest:
        text = t("quota.guest_error_generic", locale=locale)
    else:
        safe_err = scrub_sensitive_text(str(exc))[:400]
        prefix = (
            f"{t('hosts.quota_host_header', locale=locale, host=escape_html(host_label))}\n"
            if host_label
            else ""
        )
        title = t("quota.error_title", locale=locale)
        text = f"{prefix}{title}\n\n<code>{escape_html(safe_err)}</code>"
    kb = InlineKeyboardBuilder()
    if not is_guest:
        _append_host_tabs(kb, host_tabs)
    kb.row(
        styled_btn(
            t("menu.refresh", locale=locale),
            refresh_cb or CB_NAV.encode("quota_ref"),
            style="primary",
        ),
        styled_btn(t("menu.back", locale=locale), CB_NAV.encode("menu")),
    )
    return text, kb.build()


def render_close_confirm(project_label: str, *, locale: str = "en") -> tuple[str, dict[str, Any]]:
    """Build confirmation screen before unbinding a chat/topic session."""
    title = t("common.close_confirm_title", locale=locale)
    body = t("common.close_confirm_body", locale=locale, label=escape_html(project_label))
    text = f"{title}\n\n{body}"
    kb = InlineKeyboardBuilder()
    kb.row(
        styled_btn(
            t("common.close_confirm_yes", locale=locale), CB_NAV.encode("close_ok"), style="danger"
        ),
        styled_btn(t("menu.back", locale=locale), CB_NAV.encode("menu")),
    )
    return text, kb.build()
