"""Inbound Telegram update, message, voice, media-group, and turn-cancellation pipeline."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any

from agy_tg import auth_flow, oauth_handlers
from agy_tg.auth import ActorInfo, extract_actor
from agy_tg.callbacks import dispatch_callback
from agy_tg.host_types import LOCAL_HOST_ID
from agy_tg.i18n import t
from agy_tg.questions import dispatch_question_custom_input
from agy_tg.render import send_topic_message
from agy_tg.screen_router import dispatch_command, dispatch_draft_input, dispatch_reply_button
from agy_tg.ui_blank import render_unassigned_prompt
from agy_tg.voice import extract_voice_payload, transcribe_telegram_voice

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController


async def handle_update(ctrl: BridgeController, update: dict[str, Any]) -> None:
    """Authenticate and dispatch one raw Telegram update (message or callback_query)."""
    actor = extract_actor(update)
    if actor is None:
        return
    if not ctrl.auth.can_use_chat(actor):
        if isinstance(msg := update.get("message"), dict) and actor.chat_type == "private":
            await auth_flow.handle_unauthenticated_dm(
                ctrl, actor, str(msg.get("text") or "").strip()
            )
        return
    if isinstance(cb := update.get("callback_query"), dict):
        await dispatch_callback(ctrl, cb, actor_uid=actor.user_id)
    elif isinstance(msg := update.get("message"), dict):
        await handle_message(ctrl, msg, actor)


async def handle_message(ctrl: BridgeController, msg: dict[str, Any], actor: ActorInfo) -> None:
    """Route an incoming message through OAuth, media-group buffering, voice STT, or content."""
    chat_id, thread_id, uid = actor.chat_id, actor.thread_id, actor.user_id
    is_owner = ctrl.auth.is_owner(uid)
    text = str(msg.get("text") or msg.get("caption") or "").strip()
    if is_owner and ctrl.oauth.is_active(chat_id, thread_id) and text:
        await oauth_handlers.handle_oauth_reply(ctrl, msg, chat_id, thread_id, text, user_id=uid)
        return
    photos: list[Any] = raw_p if isinstance(raw_p := msg.get("photo"), list) else []
    doc: dict[str, Any] | None = raw_d if isinstance(raw_d := msg.get("document"), dict) else None
    media_group_id = msg.get("media_group_id")
    if isinstance(media_group_id, str) and media_group_id and (photos or doc is not None):
        ctrl._media_groups.add(
            actor=actor,
            media_group_id=media_group_id,
            text=text,
            photos=photos,
            document=doc,
        )
        return
    if extract_voice_payload(msg) is not None:
        vkey = (chat_id, thread_id)
        if vkey in ctrl._active_voice:
            return
        ctrl._active_voice.add(vkey)

        async def _run_voice() -> None:
            try:
                transcript = await transcribe_telegram_voice(
                    ctrl, msg, chat_id, thread_id, user_id=uid
                )
                combined = (
                    f"{text}\n\n{transcript}" if (text and transcript) else (transcript or text)
                )
                if not combined and not photos and doc is None:
                    return
                await dispatch_message_content(ctrl, actor, combined, photos, doc)
            finally:
                ctrl._active_voice.discard(vkey)

        ctrl.spawn_bg_task(_run_voice())
        return
    await dispatch_message_content(ctrl, actor, text, photos, doc)


async def dispatch_message_content(
    ctrl: BridgeController,
    actor: ActorInfo,
    text: str,
    photos: list[Any],
    doc: dict[str, Any] | None,
    extra_photos: list[dict[str, Any]] | None = None,
    extra_documents: list[dict[str, Any]] | None = None,
) -> None:
    """Dispatch normalized text/media content to UI routers, blank-topic prompt, or ACP turn."""
    chat_id, thread_id, uid = actor.chat_id, actor.thread_id, actor.user_id
    is_owner = ctrl.auth.is_owner(uid)
    has_media = bool(photos or doc is not None or extra_photos or extra_documents)
    if not has_media and await dispatch_reply_button(ctrl, chat_id, thread_id, text, user_id=uid):
        return
    if text.startswith("/"):
        head = text.split()[0]
        cmd = head.split("@")[0].lower()
        if await dispatch_command(
            ctrl, chat_id, thread_id, cmd, text[len(head) :].strip(), user_id=uid
        ):
            return
    if text and not has_media:
        if await dispatch_question_custom_input(ctrl, chat_id, thread_id, text, user_id=uid):
            return
        if is_owner and await dispatch_draft_input(ctrl, chat_id, thread_id, text, user_id=uid):
            return
    if text or has_media:
        ctrl.active_questions.pop((chat_id, thread_id), None)
        if is_owner and ctrl.store.get(chat_id, thread_id) is None:
            ctrl.pending_prompts[(chat_id, thread_id)] = (
                text,
                photos,
                doc,
                list(extra_photos or ()),
                list(extra_documents or ()),
            )
            screen = render_unassigned_prompt(
                text, has_photo=has_media, locale=ctrl.locale_for(uid)
            )
            await ctrl.send_screen(chat_id, thread_id, screen)
            return
        await ctrl.submit_prompt(
            chat_id,
            thread_id,
            text,
            photos,
            document=doc,
            extra_photos=extra_photos,
            extra_documents=extra_documents,
            user_id=uid,
        )


async def cancel_turn(
    ctrl: BridgeController, chat_id: int, thread_id: int, *, user_id: int | None = None
) -> None:
    """Cancel the currently active owner or guest turn for `(chat_id, thread_id)`."""
    rec = ctrl.store.get(chat_id, thread_id)
    loc = ctrl.locale_for(user_id if user_id is not None else (rec.user_id if rec else None))
    tkey = ctrl._find_active_turn_key(chat_id, thread_id)
    task = ctrl._active_turns.get(tkey) if tkey is not None else None
    if tkey is None or task is None or task.done():
        await send_topic_message(
            ctrl.tg, chat_id, t("common.no_active_turn", locale=loc), thread_id=thread_id
        )
        return
    active_sid = tkey[2] or ctrl._active_turn_sessions.get(tkey)
    if active_sid:
        is_guest = (
            ctrl.is_guest_user(rec.user_id) if rec is not None else ctrl.is_guest_user(user_id)
        )
        if ctrl.guest_acp and is_guest:
            target = ctrl.guest_acp
        else:
            turn_host = ctrl._active_turn_hosts.get(tkey, rec.host_id if rec else LOCAL_HOST_ID)
            target = (ctrl.hosts.get(turn_host) or ctrl.hosts.local).acp
        with contextlib.suppress(Exception):
            await target.cancel(active_sid)
    else:
        task.cancel()
    await send_topic_message(
        ctrl.tg, chat_id, t("common.stopping_turn", locale=loc), thread_id=thread_id
    )
