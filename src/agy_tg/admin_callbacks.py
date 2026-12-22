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
from agy_tg.commands import sync_guest_commands
from agy_tg.i18n import t
from agy_tg.oauth_handlers import remote_oauth_statuses, start_remote_oauth_login
from agy_tg.quota import QuotaRow
from agy_tg.quota_limits import format_user_quota_summary
from agy_tg.render import send_topic_message
from agy_tg.tg_kit.client import TelegramApiError
from agy_tg.tg_kit.markup import escape_html
from agy_tg.ui_menus import guest_reply_keyboard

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
    *,
    locale: str = "en",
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
        locale=locale,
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
    """Dispatch `k:*` admin panel callbacks; fail-closed for non-owners."""
    loc = ctrl.locale_for(actor_uid)
    if not ctrl.auth.is_owner(actor_uid):
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("admin.owner_only_alert", locale=loc), show_alert=True
        )
        return
    action = parts[0] if parts else "menu"

    if action == "menu":
        text, kb = render_access_menu(
            ctrl.user_store.list_users(),
            guest_enabled=ctrl.cfg.guest_enabled,
            active_invites=ctrl.auth.count_active_invites(),
            update_tag=ctrl.available_update_tag(),
            locale=loc,
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "inv":
        if not ctrl.cfg.guest_enabled:
            await ctrl.tg.answer_callback_query(
                cb_id,
                text=t("admin.guest_disabled_invite_alert", locale=loc),
                show_alert=True,
            )
            return
        link = ctrl.auth.create_invite_link(ttl_hours=24)
        await send_topic_message(
            ctrl.tg,
            chat_id,
            t("admin.invite_card", locale=loc, link=escape_html(link)),
            thread_id=thread_id,
        )
        if msg_id is not None:
            text, kb = render_access_menu(
                ctrl.user_store.list_users(),
                guest_enabled=ctrl.cfg.guest_enabled,
                active_invites=ctrl.auth.count_active_invites(),
                update_tag=ctrl.available_update_tag(),
                locale=loc,
            )
            await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id, text=t("admin.toast_invite_created", locale=loc))
        return

    if action == "inv_revoke":
        revoked = ctrl.auth.revoke_active_invites()
        text, kb = render_access_menu(
            ctrl.user_store.list_users(),
            guest_enabled=ctrl.cfg.guest_enabled,
            active_invites=ctrl.auth.count_active_invites(),
            update_tag=ctrl.available_update_tag(),
            locale=loc,
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("admin.toast_invites_revoked", locale=loc, count=revoked)
        )
        return

    if action == "list":
        page = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        text, kb = render_users_list(ctrl.user_store.list_users(), page=page, locale=loc)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "auth":
        admin_ok = await ctrl.oauth.profile_status("admin")
        guest_ok = await ctrl.oauth.profile_status("guest")
        remotes = await remote_oauth_statuses(ctrl)
        text, kb = render_oauth_menu(
            admin_ok=admin_ok,
            guest_ok=guest_ok,
            guest_enabled=ctrl.cfg.guest_enabled,
            remote_hosts=remotes,
            locale=loc,
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "auth_cancel":
        cancelled = await ctrl.oauth.cancel(chat_id, thread_id)
        admin_ok = await ctrl.oauth.profile_status("admin")
        guest_ok = await ctrl.oauth.profile_status("guest")
        remotes = await remote_oauth_statuses(ctrl)
        text, kb = render_oauth_menu(
            admin_ok=admin_ok,
            guest_ok=guest_ok,
            guest_enabled=ctrl.cfg.guest_enabled,
            remote_hosts=remotes,
            locale=loc,
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(
            cb_id,
            text=t(
                "admin.toast_login_cancelled" if cancelled else "admin.toast_no_active_login",
                locale=loc,
            ),
        )
        return

    if action == "login" and len(parts) > 1 and parts[1] in ("admin", "guest"):
        profile = parts[1]
        await ctrl.tg.answer_callback_query(cb_id, text=t("admin.toast_oauth_starting", locale=loc))
        url = await ctrl.oauth.start_login(chat_id, thread_id, profile, locale=loc)
        text, kb = render_oauth_prompt(profile, url, locale=loc)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        return

    if action == "hlogin" and len(parts) > 1:
        hid = parts[1]
        if ctrl.hosts.get(hid) is None:
            await ctrl.tg.answer_callback_query(cb_id, text=t("hosts.toast_not_found", locale=loc))
            return
        await ctrl.tg.answer_callback_query(cb_id, text=t("admin.toast_oauth_starting", locale=loc))
        url, hlabel = await start_remote_oauth_login(ctrl, chat_id, thread_id, hid, locale=loc)
        text, kb = render_oauth_prompt(f"host:{hid}", url, host_label=hlabel, locale=loc)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        return

    if action == "hlogout" and len(parts) > 1:
        hid = parts[1]
        backend = ctrl.hosts.get(hid)
        if backend is None:
            await ctrl.tg.answer_callback_query(cb_id, text=t("hosts.toast_not_found", locale=loc))
            return
        await ctrl.logout_oauth_profile(f"host:{hid}")
        admin_ok = await ctrl.oauth.profile_status("admin")
        guest_ok = await ctrl.oauth.profile_status("guest")
        remotes = await remote_oauth_statuses(ctrl)
        text, kb = render_oauth_menu(
            admin_ok=admin_ok,
            guest_ok=guest_ok,
            guest_enabled=ctrl.cfg.guest_enabled,
            remote_hosts=remotes,
            locale=loc,
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("admin.toast_logout_done", locale=loc, profile=backend.display_label)
        )
        return

    if action == "logout" and len(parts) > 1 and parts[1] in ("admin", "guest"):
        profile = parts[1]
        await ctrl.logout_oauth_profile(profile)
        admin_ok = await ctrl.oauth.profile_status("admin")
        guest_ok = await ctrl.oauth.profile_status("guest")
        remotes = await remote_oauth_statuses(ctrl)
        text, kb = render_oauth_menu(
            admin_ok=admin_ok,
            guest_ok=guest_ok,
            guest_enabled=ctrl.cfg.guest_enabled,
            remote_hosts=remotes,
            locale=loc,
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("admin.toast_logout_done", locale=loc, profile=profile)
        )
        return

    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("admin.toast_invalid_request", locale=loc)
        )
        return
    target_uid = int(parts[1])
    target = ctrl.user_store.get_user(target_uid)
    if target is None:
        await ctrl.tg.answer_callback_query(cb_id, text=t("admin.toast_user_not_found", locale=loc))
        return

    if action == "view":
        await _show_user_card(ctrl, chat_id, thread_id, msg_id, target_uid, locale=loc)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "appr":
        if not ctrl.cfg.guest_enabled:
            await ctrl.tg.answer_callback_query(
                cb_id,
                text=t("admin.guest_disabled_invite_alert", locale=loc),
                show_alert=True,
            )
            return
        if target.role != "owner":
            ctrl.user_store.set_role(target_uid, "guest", approved_by=actor_uid)
            guest_loc = ctrl.locale_for(target_uid)
            await sync_guest_commands(ctrl.tg, target_uid, locale=guest_loc)
            with contextlib.suppress(TelegramApiError):
                await send_topic_message(
                    ctrl.tg,
                    target_uid,
                    t("admin.guest_approved_dm", locale=guest_loc),
                    reply_markup=guest_reply_keyboard(guest_loc),
                )
        await _show_user_card(ctrl, chat_id, thread_id, msg_id, target_uid, locale=loc)
        await ctrl.tg.answer_callback_query(cb_id, text=t("admin.toast_access_granted", locale=loc))
        return

    if action == "ban":
        if target.role == "owner":
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("admin.toast_cannot_ban_owner", locale=loc)
            )
            return
        await ctrl.revoke_user_access(target_uid)
        await _show_user_card(ctrl, chat_id, thread_id, msg_id, target_uid, locale=loc)
        await ctrl.tg.answer_callback_query(cb_id, text=t("admin.toast_access_revoked", locale=loc))
        return

    if action == "del":
        if target.role == "owner":
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("admin.toast_cannot_ban_owner", locale=loc)
            )
            return
        if target.role == "guest":
            await ctrl.revoke_user_access(target_uid)
        ctrl.user_store.delete_user(target_uid)
        text, kb = render_users_list(ctrl.user_store.list_users(), page=0, locale=loc)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id, text=t("admin.toast_user_deleted", locale=loc))
        return

    if action == "m":
        cur_m, _ = ctrl.auth.effective_model_and_effort(target)
        models = await ctrl.get_available_models()
        text, kb = render_user_model_picker(target, models, current_model=cur_m, locale=loc)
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
            await _show_user_card(ctrl, chat_id, thread_id, msg_id, target_uid, locale=loc)
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("admin.toast_model_set", locale=loc, name=choice.name)
            )
        else:
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("admin.toast_model_unavailable", locale=loc)
            )
        return

    if action == "e":
        _, cur_e = ctrl.auth.effective_model_and_effort(target)
        text, kb = render_user_effort_picker(
            target, ctrl.acp.available_efforts, current_effort=cur_e, locale=loc
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "es" and len(parts) > 2:
        effort = parts[2]
        if effort not in ctrl.acp.available_efforts:
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("admin.toast_invalid_request", locale=loc)
            )
            return
        cur_m, _ = ctrl.auth.effective_model_and_effort(target)
        ctrl.user_store.set_user_model(target_uid, cur_m, effort)
        await ctrl.sync_guest_session_model(target_uid)
        await _show_user_card(ctrl, chat_id, thread_id, msg_id, target_uid, locale=loc)
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("admin.toast_effort_set", locale=loc, effort=effort)
        )
        return

    if action in ("l5", "lw"):
        win = "5h" if action == "l5" else "7d"
        text, kb = render_user_limit_picker(target, window=win, locale=loc)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "ls" and len(parts) > 3 and parts[3].isdigit():
        win, pct = parts[2], float(int(parts[3]))
        if win not in ("5h", "7d"):
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("admin.toast_invalid_request", locale=loc)
            )
            return
        lim5 = pct if win == "5h" else target.limit_5h_pct
        limw = pct if win == "7d" else target.limit_weekly_pct
        ctrl.user_store.set_user_limits(target_uid, limit_5h_pct=lim5, limit_weekly_pct=limw)
        await _show_user_card(ctrl, chat_id, thread_id, msg_id, target_uid, locale=loc)
        await ctrl.tg.answer_callback_query(cb_id, text=t("admin.toast_limit_updated", locale=loc))
        return

    if action == "sh":
        new_val = not ctrl.is_guest_shell_allowed(target_uid)
        ctrl.user_store.set_user_sandbox_shell(target_uid, new_val)
        await _show_user_card(ctrl, chat_id, thread_id, msg_id, target_uid, locale=loc)
        toast = t("admin.toast_sandbox_on" if new_val else "admin.toast_sandbox_off", locale=loc)
        await ctrl.tg.answer_callback_query(cb_id, text=toast)
        return

    await ctrl.tg.answer_callback_query(cb_id)
