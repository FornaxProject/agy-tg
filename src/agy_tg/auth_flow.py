"""Authentication flow helpers: claim, invite redemption, knock, revoke, and auth alerts."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

from agy_tg.admin_ui import render_auth_alert, render_knock_card
from agy_tg.auth import ActorInfo
from agy_tg.commands import sync_owner_commands
from agy_tg.i18n import t
from agy_tg.render import send_topic_message
from agy_tg.tg_kit.client import TelegramApiError
from agy_tg.tg_kit.markup import escape_html
from agy_tg.ui_menus import guest_reply_keyboard, reply_keyboard

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController


async def handle_unauthenticated_dm(ctrl: BridgeController, actor: ActorInfo, text: str) -> None:
    """Handle /start claim_, /start inv_, or access-knock requests from unauthorized DMs."""
    if not text.startswith("/start"):
        return
    loc = ctrl.locale_for(actor.user_id)
    parts = text.split(maxsplit=1)
    arg = parts[1].strip() if len(parts) > 1 else ""
    if arg.startswith("claim_"):
        if ctrl.auth.try_claim_owner(actor, arg[len("claim_") :]):
            await sync_owner_commands(ctrl.tg, actor.user_id, locale=loc)
            await send_topic_message(
                ctrl.tg,
                actor.chat_id,
                t("auth.owner_claimed", locale=loc),
                reply_markup=reply_keyboard(loc),
            )
            await ctrl.send_screen(
                actor.chat_id,
                0,
                ctrl.build_menu_screen(actor.chat_id, 0, user_id=actor.user_id),
            )
        return
    if arg.startswith("inv_"):
        redeemed = ctrl.auth.try_redeem_invite(actor, arg[len("inv_") :])
        if redeemed is not None:
            await send_topic_message(
                ctrl.tg,
                actor.chat_id,
                t("auth.invite_accepted", locale=loc),
                reply_markup=guest_reply_keyboard(loc),
            )
            await ctrl.send_screen(
                actor.chat_id,
                0,
                ctrl.build_menu_screen(actor.chat_id, 0, user_id=actor.user_id),
            )
            if (oid := ctrl.auth.owner_id) is not None:
                owner_loc = ctrl.locale_for(oid)
                with contextlib.suppress(TelegramApiError):
                    await send_topic_message(
                        ctrl.tg,
                        oid,
                        t(
                            "auth.new_guest_notify",
                            locale=owner_loc,
                            name=escape_html(actor.display_name),
                            user_id=actor.user_id,
                        ),
                    )
        return
    should_notify, existing = ctrl.auth.register_knock(actor)
    if existing is not None and existing.role == "banned":
        return
    if should_notify:
        await send_topic_message(
            ctrl.tg,
            actor.chat_id,
            t("auth.access_restricted", locale=loc),
        )
        if (oid := ctrl.auth.owner_id) is not None:
            text_k, kb_k = render_knock_card(actor, locale=ctrl.locale_for(oid))
            with contextlib.suppress(TelegramApiError):
                await send_topic_message(ctrl.tg, oid, text_k, reply_markup=kb_k)
    elif existing is not None and existing.role == "pending":
        await send_topic_message(
            ctrl.tg,
            actor.chat_id,
            t("auth.request_pending", locale=loc),
        )


async def notify_auth_error(ctrl: BridgeController, profile: str) -> None:
    """Alert owner with a one-click re-authentication button when OAuth fails."""
    if (oid := ctrl.auth.owner_id) is None:
        return
    host_label = ""
    if profile.startswith(("admin:", "host:")):
        hid = profile.split(":", 1)[1]
        backend = ctrl.hosts.get(hid)
        host_label = backend.display_label if backend is not None else hid
    text, kb = render_auth_alert(profile, host_label=host_label, locale=ctrl.locale_for(oid))
    with contextlib.suppress(TelegramApiError):
        await send_topic_message(ctrl.tg, oid, text, reply_markup=kb)


async def revoke_user_access(ctrl: BridgeController, target_uid: int) -> None:
    """Ban user, cancel any active turn, and evict all their live ACP workers."""
    ctrl.user_store.set_role(target_uid, "banned")
    for tkey, task in list(ctrl._active_turns.items()):
        if tkey[0] != target_uid or task.done():
            continue
        if (sid := tkey[2] or ctrl._active_turn_sessions.get(tkey)) is not None:
            cancel_acp = ctrl.guest_acp if ctrl.guest_acp is not None else ctrl.acp
            with contextlib.suppress(Exception):
                await cancel_acp.cancel(sid)
        task.cancel()
    removed = ctrl.store.delete_active_for_user(target_uid)
    for rec in removed:
        if not ctrl._is_session_bound_elsewhere(rec.session_id, (rec.chat_id, rec.thread_id)):
            if ctrl.guest_pool is not None:
                await ctrl.scheduler.close_guest_session(rec.session_id, owner_uid=target_uid)
            else:
                await ctrl.worker_pool.close(rec.session_id)
