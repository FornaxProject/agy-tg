"""In-bot Google OAuth login/logout message handlers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agy_tg.i18n import t
from agy_tg.render import delete_message_safe, send_topic_message
from agy_tg.tg_kit.markup import escape_html

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController


async def logout_oauth_profile(ctrl: BridgeController, profile: str) -> None:
    """Delete local OAuth token and stop the matching ACP subprocess."""
    await ctrl.oauth.logout(profile)
    if profile == "admin":
        await ctrl.acp.stop()
        ctrl.worker_pool.loaded_sessions.clear()
    elif profile == "guest" and ctrl.guest_acp is not None:
        await ctrl.guest_acp.stop()
        ctrl.scheduler.reset_active_guest()
        if ctrl.guest_pool is not None:
            ctrl.guest_pool.loaded_sessions.clear()


async def handle_oauth_reply(
    ctrl: BridgeController,
    msg: dict[str, Any],
    chat_id: int,
    thread_id: int,
    text: str,
    *,
    user_id: int | None = None,
) -> None:
    """Consume an owner's pasted OAuth callback URL/code and immediately delete the message."""
    loc = ctrl.locale_for(user_id if user_id is not None else ctrl.auth.owner_id)
    if isinstance(raw_mid := msg.get("message_id"), int):
        await delete_message_safe(ctrl.tg, chat_id, raw_mid)
    if text.lower() == "/cancel":
        await ctrl.oauth.cancel(chat_id, thread_id)
        await send_topic_message(
            ctrl.tg, chat_id, t("auth.oauth_cancelled", locale=loc), thread_id=thread_id
        )
        return
    ok, profile, detail = await ctrl.oauth.submit_code(chat_id, thread_id, text, locale=loc)
    if ok:
        if profile == "admin":
            await ctrl.acp.stop()
            await ctrl.acp.start()
            ctrl.worker_pool.sync_epoch()
        elif profile == "guest" and ctrl.guest_acp is not None:
            await ctrl.guest_acp.stop()
            ctrl.scheduler.reset_active_guest()
            if ctrl.guest_pool is not None:
                ctrl.guest_pool.loaded_sessions.clear()
        lbl = "Admin" if profile == "admin" else "Guest"
        await send_topic_message(
            ctrl.tg,
            chat_id,
            t("auth.oauth_authorized", locale=loc, profile=lbl),
            thread_id=thread_id,
        )
    else:
        await send_topic_message(
            ctrl.tg,
            chat_id,
            f"{t('auth.oauth_error_title', locale=loc)}\n<code>{escape_html(detail)}</code>",
            thread_id=thread_id,
        )
