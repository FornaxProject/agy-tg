"""Command, persistent reply-button, and blank-draft text router for agy-tg."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agy_tg.admin_ui import render_access_menu
from agy_tg.blank_callbacks import show_screen
from agy_tg.commands import GUEST_HELP_HTML, HELP_HTML
from agy_tg.i18n import SUPPORTED_LOCALES, t
from agy_tg.project_blank import parse_name_and_description
from agy_tg.render import send_topic_message
from agy_tg.tg_kit.markup import InlineKeyboardBuilder, escape_html
from agy_tg.ui_blank import render_blank_wizard
from agy_tg.ui_menus import (
    back_row,
    guest_reply_keyboard,
    render_close_confirm,
    reply_keyboard,
    session_display_label,
)

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

_REPLY_MENU_TEXTS = frozenset(t("reply.menu", locale=loc) for loc in SUPPORTED_LOCALES)
_REPLY_PROJ_TEXTS = frozenset(t("reply.project", locale=loc) for loc in SUPPORTED_LOCALES)
_REPLY_MODEL_TEXTS = frozenset(t("reply.model", locale=loc) for loc in SUPPORTED_LOCALES)
_REPLY_QUOTA_TEXTS = frozenset(t("reply.quota", locale=loc) for loc in SUPPORTED_LOCALES)


async def dispatch_reply_button(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    text: str,
    *,
    user_id: int | None = None,
) -> bool:
    """Handle persistent bottom-bar button presses without forwarding to ACP."""
    is_owner = user_id is None or ctrl.auth.is_owner(user_id)
    if text in _REPLY_MENU_TEXTS:
        screen = ctrl.build_menu_screen(chat_id, thread_id, user_id=user_id)
    elif is_owner and text in _REPLY_PROJ_TEXTS:
        screen = ctrl.build_projects_screen()
    elif is_owner and text in _REPLY_MODEL_TEXTS:
        screen = await ctrl.build_models_screen(chat_id, thread_id)
    elif text in _REPLY_QUOTA_TEXTS:
        screen = await ctrl.build_quota_screen(user_id=user_id)
    else:
        return False
    ctrl.cancel_draft_input(chat_id, thread_id)
    await ctrl.send_screen(chat_id, thread_id, screen)
    return True


async def dispatch_draft_input(
    ctrl: BridgeController, chat_id: int, thread_id: int, text: str
) -> bool:
    """Capture one owner message as slug/description when the blank wizard awaits input."""
    draft = ctrl.drafts.get((chat_id, thread_id))
    if draft is None or not draft.awaiting_input:
        return False
    slug, desc = parse_name_and_description(text)
    if slug is not None:
        target = ctrl.cfg.projects_root / draft.group / slug
        if target.exists() and any(target.iterdir()):
            await send_topic_message(
                ctrl.tg,
                chat_id,
                f"⚠️ <b>Каталог уже существует</b>\n\n"
                f"<code>{escape_html(draft.group)}/{escape_html(slug)}</code> не пуст. "
                "Отправь другое имя (slug) или нажми ↩️ Назад.",
                thread_id=thread_id,
            )
            return True
        draft.slug = slug
    if desc:
        draft.description = desc
    draft.awaiting_input = False
    body, kb = render_blank_wizard(draft)
    await show_screen(ctrl, chat_id, thread_id, draft.menu_message_id, body, kb)
    return True


_OWNER_ONLY_CMDS: frozenset[str] = frozenset(
    {"/blank", "/create", "/new", "/model", "/effort", "/access"}
)


async def dispatch_command(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    cmd: str,
    arg: str,
    *,
    user_id: int | None = None,
) -> bool:
    """Handle Telegram slash commands; unknown commands pass through to Antigravity."""
    is_owner = user_id is None or ctrl.auth.is_owner(user_id)
    if not is_owner and cmd in _OWNER_ONLY_CMDS:
        await send_topic_message(
            ctrl.tg,
            chat_id,
            "🔒 <b>Эта команда доступна только администратору</b>",
            thread_id=thread_id,
        )
        return True

    if cmd in ("/start", "/menu"):
        ctrl.cancel_draft_input(chat_id, thread_id)
        if cmd == "/start":
            loc = ctrl.locale_for(user_id)
            kb_reply = reply_keyboard(loc) if is_owner else guest_reply_keyboard(loc)
            await send_topic_message(
                ctrl.tg,
                chat_id,
                t("common.panel_enabled", locale=loc),
                thread_id=thread_id,
                reply_markup=kb_reply,
            )
        await ctrl.send_screen(
            chat_id, thread_id, ctrl.build_menu_screen(chat_id, thread_id, user_id=user_id)
        )
        return True

    if cmd == "/access":
        ctrl.cancel_draft_input(chat_id, thread_id)
        screen = render_access_menu(
            ctrl.user_store.list_users(), guest_enabled=ctrl.cfg.guest_enabled
        )
        await ctrl.send_screen(chat_id, thread_id, screen)
        return True

    if cmd == "/chat":
        ctrl.cancel_draft_input(chat_id, thread_id)
        await ctrl.open_chat_session(chat_id, thread_id, announce=True, user_id=user_id)
        return True

    if cmd in ("/blank", "/create"):
        draft = ctrl.get_or_create_draft(chat_id, thread_id)
        draft.awaiting_input = False
        if arg:
            slug, desc = parse_name_and_description(arg)
            if slug:
                draft.slug = slug
            if desc:
                draft.description = desc
        body, kb = render_blank_wizard(draft)
        mid = await send_topic_message(ctrl.tg, chat_id, body, thread_id=thread_id, reply_markup=kb)
        draft.menu_message_id = mid
        return True

    if cmd == "/help":
        ctrl.cancel_draft_input(chat_id, thread_id)
        kb = InlineKeyboardBuilder().row(*back_row()).build()
        await ctrl.send_screen(chat_id, thread_id, (HELP_HTML if is_owner else GUEST_HELP_HTML, kb))
        return True

    if cmd == "/new":
        ctrl.cancel_draft_input(chat_id, thread_id)
        if arg:
            tokens = arg.split()
            refs = tuple(str(ctrl.resolve_dir(t[4:])) for t in tokens[1:] if t.startswith("ref:"))
            cwd = ctrl.resolve_dir(tokens[0], create_if_new=True)
            await ctrl.open_new_session(chat_id, thread_id, str(cwd), refs, announce=True)
        else:
            await ctrl.send_screen(chat_id, thread_id, ctrl.build_projects_screen())
        return True

    if cmd == "/sessions":
        ctrl.cancel_draft_input(chat_id, thread_id)
        await ctrl.send_screen(
            chat_id, thread_id, ctrl.build_sessions_screen(chat_id, thread_id, user_id=user_id)
        )
        return True

    if cmd == "/artifacts":
        ctrl.cancel_draft_input(chat_id, thread_id)
        await ctrl.send_screen(
            chat_id, thread_id, ctrl.build_artifacts_screen(chat_id, thread_id, user_id=user_id)
        )
        return True

    if cmd in ("/model", "/effort", "/quota"):
        ctrl.cancel_draft_input(chat_id, thread_id)
        screen = (
            await ctrl.build_models_screen(chat_id, thread_id)
            if cmd == "/model"
            else await ctrl.build_efforts_screen(chat_id, thread_id)
            if cmd == "/effort"
            else await ctrl.build_quota_screen(user_id=user_id)
        )
        await ctrl.send_screen(chat_id, thread_id, screen)
        return True

    if cmd == "/cancel":
        await ctrl.cancel_turn(chat_id, thread_id)
        return True

    if cmd == "/close":
        ctrl.cancel_draft_input(chat_id, thread_id)
        rec = ctrl.store.get(chat_id, thread_id)
        if rec is None:
            await send_topic_message(
                ctrl.tg, chat_id, "⚪ <b>Активной сессии нет</b>", thread_id=thread_id
            )
        else:
            lbl = session_display_label(ctrl.cfg.projects_root, rec)
            await ctrl.send_screen(chat_id, thread_id, render_close_confirm(lbl))
        return True

    return False
