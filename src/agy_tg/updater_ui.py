"""Owner-only Telegram screens for release checks, notifications, and self-updates."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agy_tg.admin_ui import CB_ADMIN
from agy_tg.i18n import t
from agy_tg.tg_kit.markup import CallbackCodec, InlineKeyboardBuilder, escape_html
from agy_tg.ui_menus import LIST_BTN_LIMIT, styled_btn
from agy_tg.updater_apply import ApplyResult
from agy_tg.updater_check import UpdateCheckResult
from agy_tg.version import InstallKind, normalize_tag

CB_UPD = CallbackCodec("v")


def render_update_screen(
    result: UpdateCheckResult,
    *,
    install_kind: InstallKind,
    active_turns: int,
    allow_self_apply: bool,
    locale: str = "en",
) -> tuple[str, dict[str, Any]]:
    """Build the Admin Updates status card and action keyboard."""
    mode_lbl = t(
        "update.mode_git" if install_kind == "git_checkout" else "update.mode_package",
        locale=locale,
    )
    cur_lbl = normalize_tag(result.current_version)
    lines = [
        t("update.menu_title", locale=locale),
        "",
        t(
            "update.current_line",
            locale=locale,
            current=escape_html(cur_lbl),
            mode=escape_html(mode_lbl),
        ),
    ]
    if result.latest is not None:
        vbadge = (
            t("update.verified_badge", locale=locale) if result.latest.has_verified_assets else ""
        )
        lines.append(
            t(
                "update.latest_line",
                locale=locale,
                latest=escape_html(result.latest.tag_name),
                verified=vbadge,
            )
        )
    if result.checked_at:
        lines.append(
            t("update.checked_line", locale=locale, checked=escape_html(result.checked_at))
        )
    lines.append("")
    if result.error:
        lines.append(t("update.status_error", locale=locale, error=escape_html(result.error)))
    elif result.update_available and result.latest is not None:
        lines.append(t("update.status_available", locale=locale))
        if result.latest.notes_excerpt:
            lines.extend(["", escape_html(result.latest.notes_excerpt[:420])])
    elif result.latest is not None:
        lines.append(t("update.status_up_to_date", locale=locale))
    else:
        lines.append(t("update.status_unknown", locale=locale))

    if active_turns > 0:
        lines.extend(["", t("update.active_turns_line", locale=locale, count=active_turns)])
    can_apply = (
        result.update_available
        and result.latest is not None
        and allow_self_apply
        and (install_kind == "git_checkout" or result.latest.has_verified_assets)
    )
    if install_kind != "git_checkout" and not can_apply:
        lines.extend(["", t("update.package_manual_hint", locale=locale)])
    elif not allow_self_apply:
        lines.extend(["", t("update.disabled_hint", locale=locale)])

    kb = InlineKeyboardBuilder()
    if can_apply and result.latest is not None:
        kb.row(
            styled_btn(
                t("update.btn_apply", locale=locale, tag=result.latest.tag_name),
                CB_UPD.encode("ask", result.latest.tag_name),
                style="primary",
                limit=LIST_BTN_LIMIT,
            )
        )
    kb.row(
        styled_btn(t("update.btn_check", locale=locale), CB_UPD.encode("chk"), limit=LIST_BTN_LIMIT)
    )
    if result.latest is not None and result.latest.html_url:
        kb.row(
            {"text": t("update.btn_release_notes", locale=locale), "url": result.latest.html_url}
        )
    kb.row(
        styled_btn(
            t("update.btn_back_admin", locale=locale), CB_ADMIN.encode("menu"), limit=LIST_BTN_LIMIT
        )
    )
    return "\n".join(lines), kb.build()


def render_update_confirm(
    *, current_version: str, target_tag: str, locale: str = "en"
) -> tuple[str, dict[str, Any]]:
    """Build two-step confirmation card before mutating checkout and restarting service."""
    cur_esc = escape_html(normalize_tag(current_version))
    tag_esc = escape_html(target_tag)
    text = (
        f"{t('update.confirm_title', locale=locale, tag=tag_esc)}\n\n"
        f"{t('update.confirm_body', locale=locale, current=cur_esc, tag=tag_esc)}"
    )
    kb = InlineKeyboardBuilder()
    kb.row(
        styled_btn(
            t("update.btn_confirm", locale=locale),
            CB_UPD.encode("go", target_tag),
            style="primary",
            limit=LIST_BTN_LIMIT,
        )
    )
    kb.row(
        styled_btn(
            t("common.cancel", locale=locale),
            CB_UPD.encode("menu"),
            style="danger",
        )
    )
    return text, kb.build()


def render_release_alert(
    result: UpdateCheckResult,
    *,
    install_kind: InstallKind,
    allow_self_apply: bool,
    locale: str = "en",
) -> tuple[str, dict[str, Any]]:
    """Build proactive Telegram notification card sent to owner when a new GA release ships."""
    assert result.latest is not None
    rel = result.latest
    vbadge = t("update.verified_badge", locale=locale) if rel.has_verified_assets else ""
    lines = [
        t("update.alert_title", locale=locale, tag=escape_html(rel.tag_name)),
        "",
        t(
            "update.alert_versions",
            locale=locale,
            current=escape_html(normalize_tag(result.current_version)),
            tag=escape_html(rel.tag_name),
            verified=vbadge,
        ),
    ]
    if rel.notes_excerpt:
        lines.extend(["", escape_html(rel.notes_excerpt)])
    kb = InlineKeyboardBuilder()
    if allow_self_apply and (install_kind == "git_checkout" or rel.has_verified_assets):
        kb.row(
            styled_btn(
                t("update.btn_apply", locale=locale, tag=rel.tag_name),
                CB_UPD.encode("ask", rel.tag_name),
                style="primary",
                limit=LIST_BTN_LIMIT,
            )
        )
    else:
        kb.row(styled_btn(t("update.btn_panel", locale=locale), CB_UPD.encode("menu")))
    if rel.html_url:
        kb.row({"text": t("update.btn_release_notes", locale=locale), "url": rel.html_url})
    return "\n".join(lines), kb.build()


def render_apply_result(res: ApplyResult, *, unit: str, locale: str = "en") -> str:
    """Format HTML outcome after an automated self-update run."""
    tag = escape_html(res.target_tag)
    bak_name = escape_html(Path(res.backup_path).name if res.backup_path else "—")
    if res.ok and res.detail == "already_up_to_date":
        return t("update.applied_already", locale=locale, tag=tag)
    if res.ok and res.restart_triggered:
        return t(
            "update.applied_restarting",
            locale=locale,
            tag=tag,
            backup=bak_name,
            unit=escape_html(unit),
        )
    if res.ok:
        return t("update.applied_manual_restart", locale=locale, tag=tag, backup=bak_name)
    key = "update.failed_rolled_back" if res.rolled_back else "update.failed_no_rollback"
    return t(key, locale=locale, tag=tag, detail=escape_html(res.detail))
