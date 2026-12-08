"""Callback handlers for the 'Project Blank' wizard and unassigned prompt routing."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog

from agy_tg.commands import PROJECT_GROUPS
from agy_tg.project_blank import BLANK_TEMPLATES
from agy_tg.render import edit_message_safe, send_topic_message
from agy_tg.tg_kit.client import TelegramApiError
from agy_tg.ui_blank import render_blank_refs_picker, render_blank_wizard

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

log = structlog.get_logger(__name__)
_TEMPLATE_IDS = {t[0] for t in BLANK_TEMPLATES}


async def show_screen(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    message_id: int | None,
    text: str,
    reply_markup: dict[str, Any],
) -> None:
    """Update the active menu message in place, falling back to sending a new message."""
    if message_id is not None:
        try:
            await edit_message_safe(ctrl.tg, chat_id, message_id, text, reply_markup=reply_markup)
            return
        except TelegramApiError:
            log.warning("menu_edit_fallback_send", chat_id=chat_id, message_id=message_id)
    await send_topic_message(ctrl.tg, chat_id, text, thread_id=thread_id, reply_markup=reply_markup)


async def handle_blank_callback(
    ctrl: BridgeController,
    cb_id: str,
    chat_id: int,
    thread_id: int,
    msg_id: int | None,
    parts: tuple[str, ...],
) -> None:
    """Process all inline buttons inside the Project Blank wizard."""
    action = parts[0] if parts else "open"
    draft = ctrl.get_or_create_draft(chat_id, thread_id)
    draft.menu_message_id = msg_id

    if action == "open":
        draft.awaiting_input = False
        text, kb = render_blank_wizard(draft)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "grp" and len(parts) > 1 and parts[1] in PROJECT_GROUPS:
        draft.group = parts[1]
        draft.awaiting_input = False
        text, kb = render_blank_wizard(draft)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id, text=f"Группа: {draft.group}")
        return

    if action == "tpl" and len(parts) > 1 and parts[1] in _TEMPLATE_IDS:
        draft.template = parts[1]
        draft.awaiting_input = False
        text, kb = render_blank_wizard(draft)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id, text=f"Шаблон: {draft.template}")
        return

    if action == "refs":
        draft.awaiting_input = False
        group = parts[1] if len(parts) > 1 else "all"
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        projects = ctrl.refresh_projects()
        text, kb = render_blank_refs_picker(projects, set(draft.refs), group=group, page=page)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "rtog" and len(parts) >= 4 and parts[1].isdigit():
        idx = int(parts[1])
        group = parts[2]
        page = int(parts[3]) if parts[3].isdigit() else 0
        projects = ctrl.project_index or ctrl.refresh_projects()
        if 0 <= idx < len(projects):
            rel = projects[idx]
            if rel in draft.refs:
                draft.refs.remove(rel)
                toast = f"Убран: {rel}"
            else:
                draft.refs.append(rel)
                toast = f"Добавлен: {rel}"
            text, kb = render_blank_refs_picker(projects, set(draft.refs), group=group, page=page)
            await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
            await ctrl.tg.answer_callback_query(cb_id, text=toast)
            return
        await ctrl.tg.answer_callback_query(cb_id, text="Список устарел")
        return

    if action == "input":
        draft.awaiting_input = True
        text, kb = render_blank_wizard(draft)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id, text="Напиши имя и/или ТЗ в чат")
        return

    if action == "clear_name":
        draft.slug = ""
        draft.awaiting_input = False
        text, kb = render_blank_wizard(draft)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id, text="Имя сброшено")
        return

    if action == "launch":
        draft.awaiting_input = False
        toast = "Создаю проект..." if draft.slug else "Открываю инкубатор..."
        await ctrl.tg.answer_callback_query(cb_id, text=toast)
        await ctrl.launch_blank_draft(chat_id, thread_id, msg_id)
        return

    await ctrl.tg.answer_callback_query(cb_id)


async def handle_unassigned_callback(
    ctrl: BridgeController,
    cb_id: str,
    chat_id: int,
    thread_id: int,
    msg_id: int | None,
    parts: tuple[str, ...],
) -> None:
    """Process mode-selection buttons for a message sent into an empty chat/topic."""
    action = parts[0] if parts else "drop"
    if action == "chat":
        await ctrl.tg.answer_callback_query(cb_id, text="Режим: Просто чат")
        await ctrl.open_chat_session(chat_id, thread_id, announce=False)
        text, kb = ctrl.build_menu_screen(chat_id, thread_id)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.flush_pending_prompt(chat_id, thread_id)
        return

    if action == "proj":
        text, kb = ctrl.build_projects_screen()
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id, text="Выбери проект")
        return

    if action == "blank":
        pending = ctrl.pending_prompts.pop((chat_id, thread_id), None)
        draft = ctrl.get_or_create_draft(chat_id, thread_id)
        if pending is not None and pending[0]:
            draft.description = pending[0]
        draft.awaiting_input = False
        draft.menu_message_id = msg_id
        text, kb = render_blank_wizard(draft)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        toast = "ТЗ перенесено в бланк" if pending and pending[0] else "Проект-бланк"
        await ctrl.tg.answer_callback_query(cb_id, text=toast)
        return

    ctrl.pending_prompts.pop((chat_id, thread_id), None)
    text, kb = ctrl.build_menu_screen(chat_id, thread_id)
    await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
    await ctrl.tg.answer_callback_query(cb_id, text="Отменено")
