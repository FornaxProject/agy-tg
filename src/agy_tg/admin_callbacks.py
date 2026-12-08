"""Admin-only callback handlers for RBAC users, invites, hard model & 5h/7d quota limits."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

from agy_tg.admin_ui import (
    render_access_menu,
    render_oauth_menu,
    render_oauth_prompt,
    render_user_card,
    render_user_effort_picker,
    render_user_limit_picker,
    render_user_model_picker,
    render_users_list,
)
from agy_tg.blank_callbacks import show_screen
from agy_tg.quota import QuotaRow
from agy_tg.quota_limits import format_user_quota_summary
from agy_tg.render import send_topic_message
from agy_tg.tg_kit.client import TelegramApiError
from agy_tg.tg_kit.markup import escape_html

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController


async def _safe_quota_rows(ctrl: BridgeController) -> list[QuotaRow]:
    try:
        return await ctrl.fetch_guest_quota_rows()
    except Exception:
        return []


async def _show_user_card(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    msg_id: int | None,
    target_uid: int,
) -> bool:
    user = ctrl.user_store.get_user(target_uid)
    if user is None:
        return False
    model_id, _ = ctrl.auth.effective_model_and_effort(user)
    summary = format_user_quota_summary(
        user, model_id, await _safe_quota_rows(ctrl), ctrl.user_store
    )
    models = await ctrl.get_available_models()
    text, kb = render_user_card(
        user,
        models,
        summary,
        default_model=ctrl.cfg.guest_default_model,
        default_effort=ctrl.cfg.guest_default_effort,
        sandbox_shell_enabled=ctrl.is_guest_shell_allowed(target_uid),
    )
    await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
    return True


async def handle_admin_callback(
    ctrl: BridgeController,
    actor_uid: int,
    cb_id: str,
    chat_id: int,
    thread_id: int,
    msg_id: int | None,
    parts: tuple[str, ...],
) -> None:
    """Dispatch `u:*` admin panel callbacks; fail-closed for non-owners."""
    if not ctrl.auth.is_owner(actor_uid):
        await ctrl.tg.answer_callback_query(
            cb_id, text="Только для администратора", show_alert=True
        )
        return
    action = parts[0] if parts else "menu"

    if action == "menu":
        text, kb = render_access_menu(
            ctrl.user_store.list_users(), guest_enabled=ctrl.cfg.guest_enabled
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "inv":
        link = ctrl.auth.create_invite_link(ttl_hours=24)
        await send_topic_message(
            ctrl.tg,
            chat_id,
            f"🔗 <b>Одноразовая инвайт-ссылка (TTL 24 ч):</b>\n\n<code>{escape_html(link)}</code>",
            thread_id=thread_id,
        )
        await ctrl.tg.answer_callback_query(cb_id, text="Инвайт создан")
        return

    if action == "list":
        page = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        text, kb = render_users_list(ctrl.user_store.list_users(), page=page)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "auth":
        admin_ok = await ctrl.oauth.profile_status("admin")
        guest_ok = await ctrl.oauth.profile_status("guest")
        text, kb = render_oauth_menu(
            admin_ok=admin_ok, guest_ok=guest_ok, guest_enabled=ctrl.cfg.guest_enabled
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "auth_cancel":
        cancelled = await ctrl.oauth.cancel(chat_id, thread_id)
        admin_ok = await ctrl.oauth.profile_status("admin")
        guest_ok = await ctrl.oauth.profile_status("guest")
        text, kb = render_oauth_menu(
            admin_ok=admin_ok, guest_ok=guest_ok, guest_enabled=ctrl.cfg.guest_enabled
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(
            cb_id, text="Вход отменён" if cancelled else "Нет активного входа"
        )
        return

    if action == "login" and len(parts) > 1 and parts[1] in ("admin", "guest"):
        profile = parts[1]
        await ctrl.tg.answer_callback_query(cb_id, text="Запускаю Google OAuth...")
        url = await ctrl.oauth.start_login(chat_id, thread_id, profile)
        text, kb = render_oauth_prompt(profile, url)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        return

    if action == "logout" and len(parts) > 1 and parts[1] in ("admin", "guest"):
        profile = parts[1]
        await ctrl.logout_oauth_profile(profile)
        admin_ok = await ctrl.oauth.profile_status("admin")
        guest_ok = await ctrl.oauth.profile_status("guest")
        text, kb = render_oauth_menu(
            admin_ok=admin_ok, guest_ok=guest_ok, guest_enabled=ctrl.cfg.guest_enabled
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id, text=f"Выход выполнен ({profile})")
        return

    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        await ctrl.tg.answer_callback_query(cb_id, text="Некорректный запрос")
        return
    target_uid = int(parts[1])
    target = ctrl.user_store.get_user(target_uid)
    if target is None:
        await ctrl.tg.answer_callback_query(cb_id, text="Пользователь не найден")
        return

    if action == "view":
        await _show_user_card(ctrl, chat_id, thread_id, msg_id, target_uid)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "appr":
        if target.role != "owner":
            ctrl.user_store.set_role(target_uid, "guest", approved_by=actor_uid)
            with contextlib.suppress(TelegramApiError):
                await send_topic_message(
                    ctrl.tg, target_uid, "✅ <b>Доступ одобрен!</b> Нажмите /start для начала."
                )
        await _show_user_card(ctrl, chat_id, thread_id, msg_id, target_uid)
        await ctrl.tg.answer_callback_query(cb_id, text="Доступ выдан (Гость)")
        return

    if action == "ban":
        if target.role == "owner":
            await ctrl.tg.answer_callback_query(cb_id, text="Нельзя заблокировать владельца")
            return
        await ctrl.revoke_user_access(target_uid)
        await _show_user_card(ctrl, chat_id, thread_id, msg_id, target_uid)
        await ctrl.tg.answer_callback_query(cb_id, text="Доступ отозван")
        return

    if action == "m":
        cur_m, _ = ctrl.auth.effective_model_and_effort(target)
        models = await ctrl.get_available_models()
        text, kb = render_user_model_picker(target, models, current_model=cur_m)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "ms" and len(parts) > 2 and parts[2].isdigit():
        idx = int(parts[2])
        models = await ctrl.get_available_models()
        if 0 <= idx < len(models):
            choice = models[idx]
            _, cur_e = ctrl.auth.effective_model_and_effort(target)
            ctrl.user_store.set_user_model(target_uid, choice.id, cur_e)
            await ctrl.sync_guest_session_model(target_uid)
            await _show_user_card(ctrl, chat_id, thread_id, msg_id, target_uid)
            await ctrl.tg.answer_callback_query(cb_id, text=f"Модель: {choice.name}")
        else:
            await ctrl.tg.answer_callback_query(cb_id, text="Модель недоступна")
        return

    if action == "e":
        _, cur_e = ctrl.auth.effective_model_and_effort(target)
        text, kb = render_user_effort_picker(
            target, ctrl.acp.available_efforts, current_effort=cur_e
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "es" and len(parts) > 2:
        effort = parts[2]
        cur_m, _ = ctrl.auth.effective_model_and_effort(target)
        ctrl.user_store.set_user_model(target_uid, cur_m, effort)
        await ctrl.sync_guest_session_model(target_uid)
        await _show_user_card(ctrl, chat_id, thread_id, msg_id, target_uid)
        await ctrl.tg.answer_callback_query(cb_id, text=f"Мышление: {effort}")
        return

    if action in ("l5", "lw"):
        win = "5h" if action == "l5" else "7d"
        text, kb = render_user_limit_picker(target, window=win)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "ls" and len(parts) > 3 and parts[3].isdigit():
        win, pct = parts[2], float(int(parts[3]))
        lim5 = pct if win == "5h" else target.limit_5h_pct
        limw = pct if win == "7d" else target.limit_weekly_pct
        ctrl.user_store.set_user_limits(target_uid, limit_5h_pct=lim5, limit_weekly_pct=limw)
        await _show_user_card(ctrl, chat_id, thread_id, msg_id, target_uid)
        await ctrl.tg.answer_callback_query(cb_id, text="Лимит обновлён")
        return

    if action == "sh":
        new_val = not ctrl.is_guest_shell_allowed(target_uid)
        ctrl.user_store.set_user_sandbox_shell(target_uid, new_val)
        await _show_user_card(ctrl, chat_id, thread_id, msg_id, target_uid)
        toast = (
            "Песочница Python/Vision включена" if new_val else "Песочница переведена в режим чата"
        )
        await ctrl.tg.answer_callback_query(cb_id, text=toast)
        return

    await ctrl.tg.answer_callback_query(cb_id)
