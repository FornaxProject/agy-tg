"""Authentication flow helpers: claim, invite redemption, knock, revoke, and auth alerts."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

from agy_tg.admin_ui import render_auth_alert, render_knock_card
from agy_tg.auth import ActorInfo
from agy_tg.commands import sync_owner_commands
from agy_tg.render import send_topic_message
from agy_tg.tg_kit.client import TelegramApiError
from agy_tg.tg_kit.markup import escape_html
from agy_tg.ui_menus import GUEST_REPLY_KEYBOARD, REPLY_KEYBOARD

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController


async def handle_unauthenticated_dm(ctrl: BridgeController, actor: ActorInfo, text: str) -> None:
    """Handle /start claim_, /start inv_, or access-knock requests from unauthorized DMs."""
    if not text.startswith("/start"):
        return
    parts = text.split(maxsplit=1)
    arg = parts[1].strip() if len(parts) > 1 else ""
    if arg.startswith("claim_"):
        if ctrl.auth.try_claim_owner(actor, arg[len("claim_") :]):
            await sync_owner_commands(ctrl.tg, actor.user_id)
            await send_topic_message(
                ctrl.tg,
                actor.chat_id,
                "👑 <b>Вы назначены владельцем бота!</b>",
                reply_markup=REPLY_KEYBOARD,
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
                "✅ <b>Доступ открыт!</b> Можете писать вопросы прямо в чат.",
                reply_markup=GUEST_REPLY_KEYBOARD,
            )
            await ctrl.send_screen(
                actor.chat_id,
                0,
                ctrl.build_menu_screen(actor.chat_id, 0, user_id=actor.user_id),
            )
            if (oid := ctrl.auth.owner_id) is not None:
                with contextlib.suppress(TelegramApiError):
                    await send_topic_message(
                        ctrl.tg,
                        oid,
                        f"👤 Новый гость по инвайту: <b>{escape_html(actor.display_name)}</b> "
                        f"(<code>{actor.user_id}</code>)",
                    )
        return
    should_notify, existing = ctrl.auth.register_knock(actor)
    if existing is not None and existing.role == "banned":
        return
    if should_notify:
        await send_topic_message(
            ctrl.tg,
            actor.chat_id,
            "🔒 <b>Доступ ограничен.</b> Запрос отправлен администратору.",
        )
        if (oid := ctrl.auth.owner_id) is not None:
            text_k, kb_k = render_knock_card(actor)
            with contextlib.suppress(TelegramApiError):
                await send_topic_message(ctrl.tg, oid, text_k, reply_markup=kb_k)
    elif existing is not None and existing.role == "pending":
        await send_topic_message(
            ctrl.tg,
            actor.chat_id,
            "⏳ Запрос уже отправлен администратору. Ожидайте одобрения.",
        )


async def notify_auth_error(ctrl: BridgeController, profile: str) -> None:
    """Alert owner with a one-click re-authentication button when OAuth fails."""
    if (oid := ctrl.auth.owner_id) is None:
        return
    text, kb = render_auth_alert(profile)
    with contextlib.suppress(TelegramApiError):
        await send_topic_message(ctrl.tg, oid, text, reply_markup=kb)


async def revoke_user_access(ctrl: BridgeController, target_uid: int) -> None:
    """Ban user, cancel any active turn, and evict all their live ACP workers."""
    ctrl.user_store.set_role(target_uid, "banned")
    key = (target_uid, 0)
    if (task := ctrl._active_turns.get(key)) is not None and not task.done():
        if (sid := ctrl._active_turn_sessions.get(key)) is not None:
            cancel_acp = ctrl.guest_acp if ctrl.guest_acp is not None else ctrl.acp
            with contextlib.suppress(Exception):
                await cancel_acp.cancel(sid)
        task.cancel()
    removed = ctrl.store.delete_active_for_user(target_uid)
    pool = ctrl.guest_pool if ctrl.guest_pool is not None else ctrl.worker_pool
    for rec in removed:
        if not ctrl._is_session_bound_elsewhere(rec.session_id, (rec.chat_id, rec.thread_id)):
            await pool.close(rec.session_id)
