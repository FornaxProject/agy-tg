"""Admin-only Telegram screens for RBAC access, invites, user model & 5h/7d quota limits."""

from __future__ import annotations

from typing import Any

from agy_tg import __version__
from agy_tg.acp_types import ModelChoice
from agy_tg.auth import ActorInfo
from agy_tg.i18n import t
from agy_tg.tg_kit.markup import CallbackCodec, InlineKeyboardBuilder, escape_html
from agy_tg.ui_menus import (
    LIST_BTN_LIMIT,
    back_row,
    resolve_model_name,
    styled_btn,
)
from agy_tg.user_store import UserRecord
from agy_tg.version import normalize_tag

CB_ADMIN = CallbackCodec("k")
_USERS_PER_PAGE = 6
_LIMIT_PRESETS: tuple[int, ...] = (5, 10, 20, 35, 50, 0)
_ROLE_ICON: dict[str, str] = {"owner": "👑", "guest": "👤", "pending": "⏳", "banned": "🚫"}


def render_access_menu(
    users: list[UserRecord],
    *,
    guest_enabled: bool,
    update_tag: str | None = None,
    locale: str = "en",
) -> tuple[str, dict[str, Any]]:
    """Build main Admin Access panel card."""
    guests = sum(1 for u in users if u.role == "guest")
    pending = sum(1 for u in users if u.role == "pending")
    banned = sum(1 for u in users if u.role == "banned")
    mode_lbl = t("admin.mode_isolated" if guest_enabled else "admin.mode_basic", locale=locale)
    ver_lbl = escape_html(normalize_tag(__version__))
    text = (
        f"{t('admin.menu_title', locale=locale)} · <code>{ver_lbl}</code>\n\n"
        f"{t('admin.menu_counts', locale=locale, guests=guests, pending=pending, banned=banned)}\n"
        f"{t('admin.menu_guest_contour', locale=locale, mode=mode_lbl)}"
    )
    kb = InlineKeyboardBuilder()
    kb.row(
        styled_btn(
            t("admin.btn_create_invite", locale=locale), CB_ADMIN.encode("inv"), style="primary"
        ),
        styled_btn(t("admin.btn_users", locale=locale), CB_ADMIN.encode("list", 0)),
    )
    upd_btn = (
        styled_btn(
            t("update.btn_panel_new", locale=locale, tag=update_tag),
            "v:menu",
            style="primary",
        )
        if update_tag
        else styled_btn(t("update.btn_panel", locale=locale), "v:menu")
    )
    kb.row(styled_btn(t("admin.btn_oauth", locale=locale), CB_ADMIN.encode("auth")), upd_btn)
    kb.row(*back_row(locale=locale))
    return text, kb.build()


def render_knock_card(actor: ActorInfo, *, locale: str = "en") -> tuple[str, dict[str, Any]]:
    """Build admin approval card sent when an unknown user requests access."""
    uname = (
        f"@{escape_html(actor.username)}"
        if actor.username
        else t("admin.no_username", locale=locale)
    )
    user_line = t(
        "admin.knock_user", locale=locale, name=escape_html(actor.display_name), username=uname
    )
    text = (
        f"{t('admin.knock_title', locale=locale)}\n\n"
        f"{user_line}\n"
        f"Telegram ID: <code>{actor.user_id}</code>"
    )
    kb = InlineKeyboardBuilder()
    kb.row(
        styled_btn(
            t("admin.btn_approve", locale=locale),
            CB_ADMIN.encode("appr", actor.user_id),
            style="success",
        ),
        styled_btn(
            t("admin.btn_ban", locale=locale),
            CB_ADMIN.encode("ban", actor.user_id),
            style="danger",
        ),
    )
    return text, kb.build()


def render_users_list(
    users: list[UserRecord], *, page: int = 0, locale: str = "en"
) -> tuple[str, dict[str, Any]]:
    """Build paginated list of all known users."""
    kb = InlineKeyboardBuilder()
    if not users:
        text = t("admin.users_empty", locale=locale)
        kb.row(styled_btn(t("menu.back", locale=locale), CB_ADMIN.encode("menu")))
        return text, kb.build()

    pages = max(1, (len(users) + _USERS_PER_PAGE - 1) // _USERS_PER_PAGE)
    safe_page = max(0, min(page, pages - 1))
    window = users[safe_page * _USERS_PER_PAGE : (safe_page + 1) * _USERS_PER_PAGE]
    lines = [t("admin.users_title", locale=locale), ""]
    for u in window:
        icon = _ROLE_ICON.get(u.role, "•")
        name = u.display_name or (f"@{u.username}" if u.username else str(u.user_id))
        cap5 = "∞" if u.limit_5h_pct <= 0 else f"{u.limit_5h_pct:.0f}%"
        capw = "∞" if u.limit_weekly_pct <= 0 else f"{u.limit_weekly_pct:.0f}%"
        lines.append(
            f"{icon} <b>{escape_html(name)}</b> · <code>{u.user_id}</code> · {cap5}/{capw}"
        )
        kb.row(
            styled_btn(
                f"{icon} {name} ({u.role})",
                CB_ADMIN.encode("view", u.user_id),
                limit=LIST_BTN_LIMIT,
            )
        )
    if pages > 1:
        nav: list[dict[str, str]] = []
        if safe_page > 0:
            nav.append(styled_btn("◀️", CB_ADMIN.encode("list", safe_page - 1)))
        nav.append(styled_btn(f"{safe_page + 1}/{pages}", CB_ADMIN.encode("list", safe_page)))
        if safe_page + 1 < pages:
            nav.append(styled_btn("▶️", CB_ADMIN.encode("list", safe_page + 1)))
        kb.row(*nav)
    kb.row(styled_btn(t("menu.back", locale=locale), CB_ADMIN.encode("menu")))
    return "\n".join(lines), kb.build()


def render_user_card(
    user: UserRecord,
    models: list[ModelChoice],
    quota_summary: str,
    *,
    default_model: str,
    default_effort: str,
    sandbox_shell_enabled: bool = False,
    locale: str = "en",
) -> tuple[str, dict[str, Any]]:
    """Build detailed per-user management card with hard model, quota, and sandbox controls."""
    icon = _ROLE_ICON.get(user.role, "•")
    uname = f"@{user.username}" if user.username else "—"
    eff_model = user.assigned_model or default_model
    eff_effort = user.assigned_effort or default_effort
    model_lbl = resolve_model_name(eff_model, models)
    cap5 = "∞" if user.limit_5h_pct <= 0 else f"{user.limit_5h_pct:.0f}%"
    capw = "∞" if user.limit_weekly_pct <= 0 else f"{user.limit_weekly_pct:.0f}%"
    sh_lbl = t(
        "admin.sandbox_on_lbl" if sandbox_shell_enabled else "admin.sandbox_off_lbl", locale=locale
    )
    model_row = t(
        "admin.card_model",
        locale=locale,
        model=escape_html(model_lbl),
        effort=escape_html(eff_effort),
    )
    text = (
        f"{icon} <b>{escape_html(user.display_name or str(user.user_id))}</b>\n\n"
        f"ID: <code>{user.user_id}</code> · {escape_html(uname)}\n"
        f"{t('admin.card_role', locale=locale, role=escape_html(user.role))}\n"
        f"{model_row}\n"
        f"{t('admin.card_limits', locale=locale, cap5=cap5, capw=capw)}\n"
        f"{t('admin.card_usage', locale=locale, usage=escape_html(quota_summary))}\n"
        f"{t('admin.card_sandbox', locale=locale, sandbox=sh_lbl)}"
    )
    kb = InlineKeyboardBuilder()
    if user.role == "guest":
        kb.row(
            styled_btn(t("menu.model_btn", locale=locale), CB_ADMIN.encode("m", user.user_id)),
            styled_btn(t("menu.effort_btn", locale=locale), CB_ADMIN.encode("e", user.user_id)),
        )
        kb.row(
            styled_btn(t("admin.btn_limit_5h", locale=locale), CB_ADMIN.encode("l5", user.user_id)),
            styled_btn(t("admin.btn_limit_7d", locale=locale), CB_ADMIN.encode("lw", user.user_id)),
        )
        sh_btn = (
            styled_btn(
                t("admin.btn_sandbox_on", locale=locale),
                CB_ADMIN.encode("sh", user.user_id),
                style="success",
            )
            if sandbox_shell_enabled
            else styled_btn(
                t("admin.btn_sandbox_off", locale=locale), CB_ADMIN.encode("sh", user.user_id)
            )
        )
        kb.row(sh_btn)
        kb.row(
            styled_btn(
                t("admin.btn_revoke", locale=locale),
                CB_ADMIN.encode("ban", user.user_id),
                style="danger",
            )
        )
    elif user.role == "pending":
        kb.row(
            styled_btn(
                t("admin.btn_approve", locale=locale),
                CB_ADMIN.encode("appr", user.user_id),
                style="success",
            ),
            styled_btn(
                t("admin.btn_ban", locale=locale),
                CB_ADMIN.encode("ban", user.user_id),
                style="danger",
            ),
        )
    elif user.role == "banned":
        kb.row(
            styled_btn(
                t("admin.btn_restore_guest", locale=locale), CB_ADMIN.encode("appr", user.user_id)
            )
        )
    kb.row(styled_btn(t("admin.btn_back_list", locale=locale), CB_ADMIN.encode("list", 0)))
    return text, kb.build()


def render_user_model_picker(
    user: UserRecord, models: list[ModelChoice], *, current_model: str, locale: str = "en"
) -> tuple[str, dict[str, Any]]:
    """Build single-column model assignment screen for a specific guest user."""
    name = escape_html(user.display_name or str(user.user_id))
    assigned_lbl = escape_html(resolve_model_name(current_model, models))
    text = (
        f"{t('admin.user_model_title', locale=locale, name=name)}\n\n"
        f"{t('admin.user_model_assigned', locale=locale, model=assigned_lbl)}\n"
        f"{t('admin.user_model_locked', locale=locale)}"
    )
    kb = InlineKeyboardBuilder()
    for idx, choice in enumerate(models):
        prefix = "✅ " if choice.id == current_model else ""
        kb.row(
            styled_btn(
                f"{prefix}{choice.name}",
                CB_ADMIN.encode("ms", user.user_id, idx),
                limit=LIST_BTN_LIMIT,
            )
        )
    kb.row(
        styled_btn(t("admin.btn_back_user", locale=locale), CB_ADMIN.encode("view", user.user_id))
    )
    return text, kb.build()


def render_user_effort_picker(
    user: UserRecord, efforts: list[str], *, current_effort: str, locale: str = "en"
) -> tuple[str, dict[str, Any]]:
    """Build reasoning effort picker for a specific guest user."""
    name = escape_html(user.display_name or str(user.user_id))
    text = (
        f"{t('admin.user_effort_title', locale=locale, name=name)}\n\n"
        f"{t('admin.user_effort_assigned', locale=locale, effort=escape_html(current_effort))}"
    )
    kb = InlineKeyboardBuilder()
    btns = [
        styled_btn(
            f"{'✅ ' if e == current_effort else ''}{e}",
            CB_ADMIN.encode("es", user.user_id, e),
        )
        for e in efforts
    ]
    for i in range(0, len(btns), 3):
        kb.row(*btns[i : i + 3])
    kb.row(
        styled_btn(t("admin.btn_back_user", locale=locale), CB_ADMIN.encode("view", user.user_id))
    )
    return text, kb.build()


def render_user_limit_picker(
    user: UserRecord, *, window: str, locale: str = "en"
) -> tuple[str, dict[str, Any]]:
    """Build quota-share preset selector (5h or 7d) for a guest user."""
    cur = user.limit_5h_pct if window == "5h" else user.limit_weekly_pct
    title = t("admin.limit_5h_title" if window == "5h" else "admin.limit_7d_title", locale=locale)
    cur_lbl = "∞" if cur <= 0 else f"{cur:.0f}%"
    text = (
        f"📊 <b>{title}: {escape_html(user.display_name or str(user.user_id))}</b>\n\n"
        f"{t('admin.user_limit_share', locale=locale, share=cur_lbl)}"
    )
    kb = InlineKeyboardBuilder()
    btns = []
    for pct in _LIMIT_PRESETS:
        is_sel = abs(cur - pct) < 0.01
        lbl = "∞" if pct == 0 else f"{pct}%"
        btns.append(
            styled_btn(
                f"{'✅ ' if is_sel else ''}{lbl}",
                CB_ADMIN.encode("ls", user.user_id, window, pct),
            )
        )
    for i in range(0, len(btns), 3):
        kb.row(*btns[i : i + 3])
    kb.row(
        styled_btn(t("admin.btn_back_user", locale=locale), CB_ADMIN.encode("view", user.user_id))
    )
    return text, kb.build()


def render_oauth_menu(
    *,
    admin_ok: bool,
    guest_ok: bool,
    guest_enabled: bool,
    remote_hosts: list[tuple[str, str, bool]] | None = None,
    locale: str = "en",
) -> tuple[str, dict[str, Any]]:
    """Build OAuth profile status and login/logout screen for Admin, Guest, and remote SSH hosts."""
    adm_st = t(
        "admin.oauth_status_ok" if admin_ok else "admin.oauth_status_need_login", locale=locale
    )
    gst_st = t(
        "admin.oauth_status_ok" if guest_ok else "admin.oauth_status_need_login", locale=locale
    )
    lines = [
        t("admin.oauth_title", locale=locale),
        "",
        f"👑 Admin (<code>admin_acp</code>): {adm_st}",
    ]
    if guest_enabled:
        lines.append(f"👤 Guest (<code>guest_acp</code>): {gst_st}")
    else:
        lines.append(t("admin.oauth_guest_disabled", locale=locale))

    for hid, label, ok in remote_hosts or ():
        rst = t("admin.oauth_status_ok" if ok else "admin.oauth_status_need_login", locale=locale)
        lines.append(f"🖥 {escape_html(label)} (<code>{escape_html(hid)}</code>): {rst}")

    kb = InlineKeyboardBuilder()
    kb.row(
        styled_btn(
            t("admin.btn_login_admin", locale=locale),
            CB_ADMIN.encode("login", "admin"),
            style="primary",
        ),
        styled_btn(
            t("admin.btn_logout_admin", locale=locale),
            CB_ADMIN.encode("logout", "admin"),
            style="danger",
        ),
    )
    if guest_enabled:
        kb.row(
            styled_btn(
                t("admin.btn_login_guest", locale=locale),
                CB_ADMIN.encode("login", "guest"),
                style="primary",
            ),
            styled_btn(
                t("admin.btn_logout_guest", locale=locale),
                CB_ADMIN.encode("logout", "guest"),
                style="danger",
            ),
        )
    for hid, label, _ok in remote_hosts or ():
        kb.row(
            styled_btn(
                f"🔑 {label}",
                CB_ADMIN.encode("hlogin", hid),
                style="primary",
            ),
            styled_btn(
                f"🚪 {label}",
                CB_ADMIN.encode("hlogout", hid),
                style="danger",
            ),
        )
    kb.row(styled_btn(t("menu.back", locale=locale), CB_ADMIN.encode("menu")))
    return "\n".join(lines), kb.build()


def render_oauth_prompt(
    profile: str, oauth_url: str, *, host_label: str = "", locale: str = "en"
) -> tuple[str, dict[str, Any]]:
    """Build Google OAuth link card prompting owner to paste the callback code/URL."""
    if profile.startswith(("host:", "admin:")):
        title = host_label or profile.split(":", 1)[1]
    else:
        title = "Admin" if profile == "admin" else "Guest"
    text = (
        f"{t('admin.oauth_prompt_title', locale=locale, profile=escape_html(title))}\n\n"
        f"{t('admin.oauth_prompt_step1', locale=locale)}\n"
        f"{t('admin.oauth_prompt_step2', locale=locale)}\n\n"
        f"{t('admin.oauth_prompt_note', locale=locale)}"
    )
    kb = InlineKeyboardBuilder()
    kb.row({"text": t("admin.btn_open_oauth", locale=locale), "url": oauth_url})
    kb.row(
        styled_btn(
            t("common.cancel", locale=locale), CB_ADMIN.encode("auth_cancel"), style="danger"
        )
    )
    return text, kb.build()


def render_auth_alert(
    profile: str, *, host_label: str = "", locale: str = "en"
) -> tuple[str, dict[str, Any]]:
    """Build proactive alert sent to owner when an ACP profile hits an OAuth error."""
    if profile.startswith(("admin:", "host:")):
        hid = profile.split(":", 1)[1]
        title = host_label or hid
        cb = CB_ADMIN.encode("hlogin", hid)
    else:
        title = "Admin" if profile == "admin" else "Guest"
        cb = CB_ADMIN.encode("login", profile)
    text = (
        f"{t('admin.alert_reauth_title', locale=locale, profile=escape_html(title))}\n\n"
        f"{t('admin.alert_reauth_body', locale=locale)}"
    )
    kb = InlineKeyboardBuilder()
    kb.row(
        styled_btn(
            t("admin.btn_refresh_auth", locale=locale),
            cb,
            style="primary",
        )
    )
    return text, kb.build()
