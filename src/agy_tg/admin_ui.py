"""Admin-only Telegram screens for RBAC access, invites, user model & 5h/7d quota limits."""

from __future__ import annotations

from typing import Any

from agy_tg.acp_types import ModelChoice
from agy_tg.auth import ActorInfo
from agy_tg.tg_kit.markup import CallbackCodec, InlineKeyboardBuilder, escape_html
from agy_tg.ui_menus import (
    LIST_BTN_LIMIT,
    back_row,
    resolve_model_name,
    styled_btn,
)
from agy_tg.user_store import UserRecord

CB_ADMIN = CallbackCodec("k")
_USERS_PER_PAGE = 6
_LIMIT_PRESETS: tuple[int, ...] = (5, 10, 20, 35, 50, 0)
_ROLE_ICON: dict[str, str] = {"owner": "👑", "guest": "👤", "pending": "⏳", "banned": "🚫"}


def render_access_menu(
    users: list[UserRecord], *, guest_enabled: bool
) -> tuple[str, dict[str, Any]]:
    """Build main Admin Access panel card."""
    guests = sum(1 for u in users if u.role == "guest")
    pending = sum(1 for u in users if u.role == "pending")
    banned = sum(1 for u in users if u.role == "banned")
    mode_lbl = "🟢 включён (изолированный guest_acp)" if guest_enabled else "🟡 базовый (Stage 1)"
    text = (
        "🔐 <b>Доступ и пользователи</b>\n\n"
        f"Гости: <b>{guests}</b> · Ожидают: <b>{pending}</b> · В бане: <b>{banned}</b>\n"
        f"Гостевой контур: {mode_lbl}"
    )
    kb = InlineKeyboardBuilder()
    kb.row(
        styled_btn("➕ Создать инвайт", CB_ADMIN.encode("inv"), style="primary"),
        styled_btn("👥 Пользователи", CB_ADMIN.encode("list", 0)),
    )
    kb.row(styled_btn("🔑 Авторизация agy", CB_ADMIN.encode("auth")))
    kb.row(*back_row())
    return text, kb.build()


def render_knock_card(actor: ActorInfo) -> tuple[str, dict[str, Any]]:
    """Build admin approval card sent when an unknown user requests access."""
    uname = f"@{actor.username}" if actor.username else "<i>без username</i>"
    text = (
        "🔔 <b>Запрос доступа к боту</b>\n\n"
        f"Пользователь: <b>{escape_html(actor.display_name)}</b> ({uname})\n"
        f"Telegram ID: <code>{actor.user_id}</code>"
    )
    kb = InlineKeyboardBuilder()
    kb.row(
        styled_btn("✅ Одобрить", CB_ADMIN.encode("appr", actor.user_id), style="success"),
        styled_btn("🚫 Блокировать", CB_ADMIN.encode("ban", actor.user_id), style="danger"),
    )
    return text, kb.build()


def render_users_list(users: list[UserRecord], *, page: int = 0) -> tuple[str, dict[str, Any]]:
    """Build paginated list of all known users."""
    kb = InlineKeyboardBuilder()
    if not users:
        text = "👥 <b>Пользователи</b>\n\nСписок пока пуст."
        kb.row(styled_btn("↩️ Назад", CB_ADMIN.encode("menu")))
        return text, kb.build()

    pages = max(1, (len(users) + _USERS_PER_PAGE - 1) // _USERS_PER_PAGE)
    safe_page = max(0, min(page, pages - 1))
    window = users[safe_page * _USERS_PER_PAGE : (safe_page + 1) * _USERS_PER_PAGE]
    lines = ["👥 <b>Пользователи</b>", ""]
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
    kb.row(styled_btn("↩️ Назад", CB_ADMIN.encode("menu")))
    return "\n".join(lines), kb.build()


def render_user_card(
    user: UserRecord,
    models: list[ModelChoice],
    quota_summary: str,
    *,
    default_model: str,
    default_effort: str,
    sandbox_shell_enabled: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Build detailed per-user management card with hard model, quota, and sandbox controls."""
    icon = _ROLE_ICON.get(user.role, "•")
    uname = f"@{user.username}" if user.username else "—"
    eff_model = user.assigned_model or default_model
    eff_effort = user.assigned_effort or default_effort
    model_lbl = resolve_model_name(eff_model, models)
    cap5 = "∞" if user.limit_5h_pct <= 0 else f"{user.limit_5h_pct:.0f}%"
    capw = "∞" if user.limit_weekly_pct <= 0 else f"{user.limit_weekly_pct:.0f}%"
    sh_lbl = "🟢 Python/Vision ВКЛ" if sandbox_shell_enabled else "⚪ только чат и артефакты"
    text = (
        f"{icon} <b>{escape_html(user.display_name or str(user.user_id))}</b>\n\n"
        f"ID: <code>{user.user_id}</code> · {escape_html(uname)}\n"
        f"Роль: <code>{escape_html(user.role)}</code>\n"
        f"Модель: <code>{escape_html(model_lbl)}</code> · <code>{escape_html(eff_effort)}</code>\n"
        f"Лимиты: 5h <code>{cap5}</code> · 7d <code>{capw}</code>\n"
        f"Расход: <code>{escape_html(quota_summary)}</code>\n"
        f"Песочница: {sh_lbl}"
    )
    kb = InlineKeyboardBuilder()
    if user.role == "guest":
        kb.row(
            styled_btn("🧠 Модель", CB_ADMIN.encode("m", user.user_id)),
            styled_btn("⚡ Мышление", CB_ADMIN.encode("e", user.user_id)),
        )
        kb.row(
            styled_btn("📊 Лимит 5h", CB_ADMIN.encode("l5", user.user_id)),
            styled_btn("📅 Лимит 7d", CB_ADMIN.encode("lw", user.user_id)),
        )
        sh_btn = (
            styled_btn("🛠 Песочница: ВКЛ", CB_ADMIN.encode("sh", user.user_id), style="success")
            if sandbox_shell_enabled
            else styled_btn("🔒 Песочница: ВЫКЛ", CB_ADMIN.encode("sh", user.user_id))
        )
        kb.row(sh_btn)
        kb.row(
            styled_btn("🚫 Отозвать доступ", CB_ADMIN.encode("ban", user.user_id), style="danger")
        )
    elif user.role == "pending":
        kb.row(
            styled_btn("✅ Одобрить", CB_ADMIN.encode("appr", user.user_id), style="success"),
            styled_btn("🚫 Блокировать", CB_ADMIN.encode("ban", user.user_id), style="danger"),
        )
    elif user.role == "banned":
        kb.row(styled_btn("♻️ Вернуть гостя", CB_ADMIN.encode("appr", user.user_id)))
    kb.row(styled_btn("↩️ К списку", CB_ADMIN.encode("list", 0)))
    return text, kb.build()


def render_user_model_picker(
    user: UserRecord, models: list[ModelChoice], *, current_model: str
) -> tuple[str, dict[str, Any]]:
    """Build single-column model assignment screen for a specific guest user."""
    text = (
        f"🧠 <b>Модель для {escape_html(user.display_name or str(user.user_id))}</b>\n\n"
        f"Назначена: <code>{escape_html(resolve_model_name(current_model, models))}</code>\n"
        "<i>Пользователь не может изменить выбранную модель самостоятельно.</i>"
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
    kb.row(styled_btn("↩️ К пользователю", CB_ADMIN.encode("view", user.user_id)))
    return text, kb.build()


def render_user_effort_picker(
    user: UserRecord, efforts: list[str], *, current_effort: str
) -> tuple[str, dict[str, Any]]:
    """Build reasoning effort picker for a specific guest user."""
    text = (
        f"⚡ <b>Мышление для {escape_html(user.display_name or str(user.user_id))}</b>\n\n"
        f"Назначено: <code>{escape_html(current_effort)}</code>"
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
    kb.row(styled_btn("↩️ К пользователю", CB_ADMIN.encode("view", user.user_id)))
    return text, kb.build()


def render_user_limit_picker(user: UserRecord, *, window: str) -> tuple[str, dict[str, Any]]:
    """Build quota-share preset selector (5h or 7d) for a guest user."""
    cur = user.limit_5h_pct if window == "5h" else user.limit_weekly_pct
    title = "5-часовой лимит" if window == "5h" else "Недельный лимит"
    cur_lbl = "∞" if cur <= 0 else f"{cur:.0f}%"
    text = (
        f"📊 <b>{title}: {escape_html(user.display_name or str(user.user_id))}</b>\n\n"
        f"Текущая доля аккаунта: <code>{cur_lbl}</code>"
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
    kb.row(styled_btn("↩️ К пользователю", CB_ADMIN.encode("view", user.user_id)))
    return text, kb.build()


def render_oauth_menu(
    *, admin_ok: bool, guest_ok: bool, guest_enabled: bool
) -> tuple[str, dict[str, Any]]:
    """Build OAuth profile status and login/logout screen for Admin and Guest."""
    adm_st = "🟢 Активен" if admin_ok else "🔴 Требуется вход"
    gst_st = "🟢 Активен" if guest_ok else "🔴 Требуется вход"
    lines = [
        "🔑 <b>Авторизация Google Antigravity</b>",
        "",
        f"👑 Admin (<code>admin_acp</code>): {adm_st}",
    ]
    if guest_enabled:
        lines.append(f"👤 Guest (<code>guest_acp</code>): {gst_st}")
    else:
        lines.append("👤 Guest (<code>guest_acp</code>): ⚪ отключён")

    kb = InlineKeyboardBuilder()
    kb.row(
        styled_btn("🔑 Войти (Admin)", CB_ADMIN.encode("login", "admin"), style="primary"),
        styled_btn("🚪 Выйти (Admin)", CB_ADMIN.encode("logout", "admin"), style="danger"),
    )
    if guest_enabled:
        kb.row(
            styled_btn("🔑 Войти (Guest)", CB_ADMIN.encode("login", "guest"), style="primary"),
            styled_btn("🚪 Выйти (Guest)", CB_ADMIN.encode("logout", "guest"), style="danger"),
        )
    kb.row(styled_btn("↩️ Назад", CB_ADMIN.encode("menu")))
    return "\n".join(lines), kb.build()


def render_oauth_prompt(profile: str, oauth_url: str) -> tuple[str, dict[str, Any]]:
    """Build Google OAuth link card prompting owner to paste the callback code/URL."""
    title = "Admin" if profile == "admin" else "Guest"
    text = (
        f"🔐 <b>Вход в Google ({title})</b>\n\n"
        "1. Нажмите кнопку ниже и войдите в Google.\n"
        "2. Скопируйте полученный код или полный URL страницы и отправьте сюда.\n\n"
        "<i>Ваше сообщение с кодом будет немедленно удалено. TTL: 5 мин.</i>"
    )
    kb = InlineKeyboardBuilder()
    kb.row({"text": "🌐 Открыть Google OAuth", "url": oauth_url})
    kb.row(styled_btn("❌ Отмена", CB_ADMIN.encode("auth_cancel"), style="danger"))
    return text, kb.build()


def render_auth_alert(profile: str) -> tuple[str, dict[str, Any]]:
    """Build proactive alert sent to owner when an ACP profile hits an OAuth error."""
    title = "Admin" if profile == "admin" else "Guest"
    text = (
        f"🔑 <b>Требуется повторная авторизация ({title})</b>\n\n"
        "Профиль получил ошибку OAuth от Google Antigravity."
    )
    kb = InlineKeyboardBuilder()
    kb.row(
        styled_btn("🔑 Обновить авторизацию", CB_ADMIN.encode("login", profile), style="primary")
    )
    return text, kb.build()
