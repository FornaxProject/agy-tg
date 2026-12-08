"""Optional per-topic pinned status card (pin, auto-refresh, unpin)."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

import structlog

from agy_tg.commands import label_cwd
from agy_tg.render import delete_message_safe, send_topic_message
from agy_tg.store import SessionRecord
from agy_tg.tg_kit.client import TelegramApiError
from agy_tg.tg_kit.markup import escape_html
from agy_tg.ui_menus import resolve_model_name

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

log = structlog.get_logger(__name__)


def format_pinned_card(
    ctrl: BridgeController, chat_id: int, thread_id: int, rec: SessionRecord | None
) -> str:
    """Render compact HTML status card suitable for pinning in a topic."""
    scope = f"Топик #{thread_id}" if thread_id > 0 else "Личный чат"
    lines = [f"📌 <b>Antigravity · {scope}</b>"]
    if rec is None:
        lines.append("⚪ <i>Нет активной сессии</i>")
        return "\n".join(lines)
    if rec.mode == "chat":
        lines.append("💬 Режим: <b>Просто чат</b>")
    elif rec.mode == "blank":
        lines.append("✨ Режим: <b>Бланк-инкубатор</b>")
    else:
        proj = escape_html(label_cwd(ctrl.cfg.projects_root, rec.cwd))
        lines.append(f"📁 Проект: <code>{proj}</code>")
    model_lbl = escape_html(resolve_model_name(rec.model, ctrl.acp.available_models))
    lines.append(f"🧠 Модель: <code>{model_lbl}</code> · <code>{escape_html(rec.effort)}</code>")
    if ctrl.is_turn_active(chat_id, thread_id):
        state = "⏳ выполняется ход"
    elif ctrl.worker_pool.is_loaded(rec.session_id):
        state = "🟢 воркер горячий"
    else:
        state = "💤 воркер в спячке"
    lines.append(f"⚡ Статус: {state}")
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
