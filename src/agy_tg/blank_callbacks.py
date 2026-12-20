"""Callback handlers for the 'Project Blank' wizard and unassigned prompt routing."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog

from agy_tg.i18n import t
from agy_tg.project_blank import BLANK_TEMPLATES, is_valid_group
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
    *,
    actor_uid: int | None = None,
) -> None:
    """Process all inline buttons inside the Project Blank wizard."""
    loc = ctrl.locale_for(actor_uid if actor_uid is not None else ctrl.auth.owner_id)
    action = parts[0] if parts else "open"
    draft = ctrl.get_or_create_draft(chat_id, thread_id)
    draft.menu_message_id = msg_id

    active_host = ctrl.chat_host_id(chat_id, thread_id, user_id=actor_uid)
    groups = ctrl.project_groups_for_host(active_host)

    if action == "open":
        draft.awaiting_input = False
        text, kb = render_blank_wizard(draft, groups=groups, locale=loc)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "grp" and len(parts) > 1:
        raw_grp = "" if parts[1] == "." else parts[1]
        if is_valid_group(raw_grp):
            draft.group = raw_grp
            draft.awaiting_input = False
            text, kb = render_blank_wizard(draft, groups=groups, locale=loc)
            await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
            grp_lbl = draft.group or t("blank.root_group", locale=loc)
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("blank.toast_group", locale=loc, group=grp_lbl)
            )
            return

    if action == "tpl" and len(parts) > 1 and parts[1] in _TEMPLATE_IDS:
        draft.template = parts[1]
        draft.awaiting_input = False
        text, kb = render_blank_wizard(draft, groups=groups, locale=loc)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("blank.toast_template", locale=loc, template=draft.template)
        )
        return

    if action == "refs":
        draft.awaiting_input = False
        group = parts[1] if len(parts) > 1 else "all"
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        active_host = ctrl.chat_host_id(chat_id, thread_id, user_id=actor_uid)
        projects, _ = await ctrl.refresh_projects_for_host(active_host)
        text, kb = render_blank_refs_picker(
            projects, set(draft.refs), group=group, page=page, locale=loc
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "rtog" and len(parts) >= 4 and parts[1].isdigit():
        idx = int(parts[1])
        group = parts[2]
        page = int(parts[3]) if parts[3].isdigit() else 0
        active_host = ctrl.chat_host_id(chat_id, thread_id, user_id=actor_uid)
        projects = ctrl.cached_projects_for_host(active_host)
        if not projects:
            projects, _ = await ctrl.refresh_projects_for_host(active_host)
        if 0 <= idx < len(projects):
            rel = projects[idx]
            if rel in draft.refs:
                draft.refs.remove(rel)
                toast = t("blank.toast_ref_removed", locale=loc, rel=rel)
            else:
                draft.refs.append(rel)
                toast = t("blank.toast_ref_added", locale=loc, rel=rel)
            text, kb = render_blank_refs_picker(
                projects, set(draft.refs), group=group, page=page, locale=loc
            )
            await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
            await ctrl.tg.answer_callback_query(cb_id, text=toast)
            return
        await ctrl.tg.answer_callback_query(cb_id, text=t("blank.toast_list_stale", locale=loc))
        return

    if action == "input":
        draft.awaiting_input = True
        text, kb = render_blank_wizard(draft, groups=groups, locale=loc)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id, text=t("blank.toast_send_input", locale=loc))
        return

    if action == "clear_name":
        draft.slug = ""
        draft.awaiting_input = False
        text, kb = render_blank_wizard(draft, groups=groups, locale=loc)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id, text=t("blank.toast_name_cleared", locale=loc))
        return

    if action == "launch":
        draft.awaiting_input = False
        toast = t(
            "blank.toast_creating" if draft.slug else "blank.toast_opening_incubator", locale=loc
        )
        await ctrl.tg.answer_callback_query(cb_id, text=toast)
        await ctrl.launch_blank_draft(chat_id, thread_id, msg_id, user_id=actor_uid)
        return

    await ctrl.tg.answer_callback_query(cb_id)


async def handle_unassigned_callback(
    ctrl: BridgeController,
    cb_id: str,
    chat_id: int,
    thread_id: int,
    msg_id: int | None,
    parts: tuple[str, ...],
    *,
    actor_uid: int | None = None,
) -> None:
    """Process mode-selection buttons for a message sent into an empty chat/topic."""
    loc = ctrl.locale_for(actor_uid if actor_uid is not None else ctrl.auth.owner_id)
    action = parts[0] if parts else "drop"
    if action == "chat":
        await ctrl.tg.answer_callback_query(cb_id, text=t("blank.toast_mode_chat", locale=loc))
        await ctrl.open_chat_session(chat_id, thread_id, announce=False, user_id=actor_uid)
        text, kb = ctrl.build_menu_screen(chat_id, thread_id, user_id=actor_uid)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.flush_pending_prompt(chat_id, thread_id, user_id=actor_uid)
        return

    if action == "proj":
        text, kb = await ctrl.build_projects_screen_async(chat_id, thread_id, user_id=actor_uid)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id, text=t("blank.toast_pick_project", locale=loc))
        return

    if action == "blank":
        pending = ctrl.pending_prompts.pop((chat_id, thread_id), None)
        draft = ctrl.get_or_create_draft(chat_id, thread_id)
        if pending is not None and pending[0]:
            draft.description = pending[0]
        draft.awaiting_input = False
        draft.menu_message_id = msg_id
        active_host = ctrl.chat_host_id(chat_id, thread_id, user_id=actor_uid)
        groups = ctrl.project_groups_for_host(active_host)
        text, kb = render_blank_wizard(draft, groups=groups, locale=loc)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        toast = t(
            "blank.toast_spec_copied" if pending and pending[0] else "blank.toast_blank_opened",
            locale=loc,
        )
        await ctrl.tg.answer_callback_query(cb_id, text=toast)
        return

    ctrl.pending_prompts.pop((chat_id, thread_id), None)
    text, kb = ctrl.build_menu_screen(chat_id, thread_id, user_id=actor_uid)
    await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
    await ctrl.tg.answer_callback_query(cb_id, text=t("blank.toast_cancelled", locale=loc))
