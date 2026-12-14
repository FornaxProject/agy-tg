"""Optional per-topic pinned status card (pin, auto-refresh, unpin)."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

import structlog

from agy_tg.commands import label_cwd
from agy_tg.i18n import t
from agy_tg.render import delete_message_safe, send_topic_message
from agy_tg.store import SessionRecord
from agy_tg.tg_kit.client import TelegramApiError
from agy_tg.tg_kit.markup import escape_html
from agy_tg.ui_menus import resolve_model_name

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

log = structlog.get_logger(__name__)


def format_pinned_card(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    rec: SessionRecord | None,
    *,
    locale: str | None = None,
) -> str:
    """Render compact HTML status card suitable for pinning in a topic."""
    loc = locale or ctrl.locale_for(rec.user_id if rec and rec.user_id else ctrl.auth.owner_id)
    scope = (
        t("menu.scope_topic", locale=loc, thread_id=thread_id)
        if thread_id > 0
        else t("menu.scope_dm", locale=loc)
    )
    lines = [t("pinned.title", locale=loc, scope=scope)]
    if rec is None:
        lines.append(t("pinned.no_session", locale=loc))
        return "\n".join(lines)
    backend = ctrl.hosts.get(rec.host_id) or ctrl.hosts.local
    if ctrl.hosts.is_multi_host:
        lines.append(t("menu.host_row", locale=loc, host=escape_html(backend.display_label)))
    if rec.mode == "chat":
        lines.append(t("pinned.mode_chat", locale=loc))
    elif rec.mode == "blank":
        lines.append(t("pinned.mode_blank", locale=loc))
    else:
        proj = escape_html(label_cwd(ctrl.projects_root_for(rec.host_id), rec.cwd))
        lines.append(t("menu.project_row", locale=loc, project=proj))
    models = backend.acp.available_models or ctrl.acp.available_models
    model_lbl = escape_html(resolve_model_name(rec.model, models))
    lines.append(t("menu.model_row", locale=loc, model=model_lbl, effort=escape_html(rec.effort)))
    if ctrl.is_turn_active(chat_id, thread_id, session_id=rec.session_id):
        state = t("pinned.worker_busy", locale=loc)
    elif backend.pool.is_loaded(rec.session_id):
        state = t("pinned.worker_hot", locale=loc)
    else:
        state = t("pinned.worker_idle", locale=loc)
    lines.append(t("menu.status_row", locale=loc, status=state))
    return "\n".join(lines)


async def refresh_pinned_status(
    ctrl: BridgeController, chat_id: int, thread_id: int, *, msg_id: int | None = None
) -> None:
    """Silently update the topic's pinned status card if one is currently pinned."""
    target_id = msg_id if msg_id is not None else ctrl.store.get_pinned_msg_id(chat_id, thread_id)
    if target_id is None:
        return
    rec = ctrl.store.get(chat_id, thread_id)
    text = format_pinned_card(ctrl, chat_id, thread_id, rec)
    try:
        await ctrl.tg.edit_message_text(chat_id, target_id, text, parse_mode="HTML")
    except TelegramApiError as exc:
        desc = str(exc).lower()
        if "message is not modified" in desc:
            return
        if "message to edit not found" in desc or "message_id_invalid" in desc:
            ctrl.store.set_pinned_msg_id(chat_id, thread_id, None)
            return
        log.warning("pinned_status_edit_failed", chat_id=chat_id, thread_id=thread_id, err=str(exc))


async def toggle_pinned_status(ctrl: BridgeController, chat_id: int, thread_id: int) -> bool:
    """Pin a new status card for the topic, or unpin and delete the existing one."""
    existing = ctrl.store.get_pinned_msg_id(chat_id, thread_id)
    if existing is not None:
        with contextlib.suppress(TelegramApiError):
            await ctrl.tg.call_method(
                "unpinChatMessage", {"chat_id": chat_id, "message_id": existing}
            )
        await delete_message_safe(ctrl.tg, chat_id, existing)
        ctrl.store.set_pinned_msg_id(chat_id, thread_id, None)
        return False

    rec = ctrl.store.get(chat_id, thread_id)
    text = format_pinned_card(ctrl, chat_id, thread_id, rec)
    msg_id = await send_topic_message(ctrl.tg, chat_id, text, thread_id=thread_id)
    if msg_id is None:
        return False
    try:
        await ctrl.tg.call_method(
            "pinChatMessage",
            {"chat_id": chat_id, "message_id": msg_id, "disable_notification": True},
        )
    except TelegramApiError as exc:
        log.warning("pin_chat_message_failed", chat_id=chat_id, msg_id=msg_id, err=str(exc))
    ctrl.store.set_pinned_msg_id(chat_id, thread_id, msg_id)
    return True
