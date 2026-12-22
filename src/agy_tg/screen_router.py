"""Command, persistent reply-button, and blank-draft text router for agy-tg."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agy_tg.admin_ui import render_access_menu
from agy_tg.blank_callbacks import show_screen
from agy_tg.commands import help_html
from agy_tg.host_callbacks import build_hosts_screen
from agy_tg.i18n import SUPPORTED_LOCALES, t
from agy_tg.project_blank import parse_name_and_description
from agy_tg.render import send_topic_message
from agy_tg.status_ui import build_status_screen
from agy_tg.tg_kit.markup import InlineKeyboardBuilder, escape_html
from agy_tg.ui_blank import render_blank_wizard
from agy_tg.ui_menus import (
    back_row,
    guest_reply_keyboard,
    render_close_confirm,
    reply_keyboard,
    session_display_label,
)
from agy_tg.updater_ui import render_update_screen
from agy_tg.version import detect_install_kind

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
        screen = await ctrl.build_projects_screen_async(chat_id, thread_id, user_id=user_id)
    elif is_owner and text in _REPLY_MODEL_TEXTS:
        screen = await ctrl.build_models_screen(chat_id, thread_id, user_id=user_id)
    elif text in _REPLY_QUOTA_TEXTS:
        screen = await ctrl.build_quota_screen(
            user_id=user_id, chat_id=chat_id, thread_id=thread_id
        )
    else:
        return False
    ctrl.cancel_draft_input(chat_id, thread_id)
    await ctrl.send_screen(chat_id, thread_id, screen)
    return True


async def dispatch_draft_input(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    text: str,
    *,
    user_id: int | None = None,
) -> bool:
    """Capture one owner message as slug/description when the blank wizard awaits input."""
    draft = ctrl.drafts.get((chat_id, thread_id))
    if draft is None or not draft.awaiting_input:
        return False
    loc = ctrl.locale_for(user_id if user_id is not None else ctrl.auth.owner_id)
    slug, desc = parse_name_and_description(text)
    active_host = ctrl.chat_host_id(chat_id, thread_id, user_id=user_id)
    if slug is not None:
        backend = ctrl.hosts.require(active_host)
        if await backend.transport.dir_exists_nonempty(draft.group, slug):
            dir_body = t(
                "blank.dir_exists_body",
                locale=loc,
                group=escape_html(draft.group or t("blank.root_group", locale=loc)),
                slug=escape_html(slug),
            )
            await send_topic_message(
                ctrl.tg,
                chat_id,
                f"{t('blank.dir_exists_title', locale=loc)}\n\n{dir_body}",
                thread_id=thread_id,
            )
            return True
        draft.slug = slug
    if desc:
        draft.description = desc
    draft.awaiting_input = False
    groups = ctrl.project_groups_for_host(active_host)
    body, kb = render_blank_wizard(draft, groups=groups, locale=loc)
    await show_screen(ctrl, chat_id, thread_id, draft.menu_message_id, body, kb)
    return True


_OWNER_ONLY_CMDS: frozenset[str] = frozenset(
    {"/blank", "/create", "/new", "/model", "/effort", "/access", "/host", "/status", "/update"}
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
    loc = ctrl.locale_for(user_id)
    is_owner = user_id is None or ctrl.auth.is_owner(user_id)
    if not is_owner and cmd in _OWNER_ONLY_CMDS:
        await send_topic_message(
            ctrl.tg,
            chat_id,
            t("common.owner_only_cmd", locale=loc),
            thread_id=thread_id,
        )
        return True

    if cmd in ("/start", "/menu"):
        ctrl.cancel_draft_input(chat_id, thread_id)
        if cmd == "/start":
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

    if cmd == "/status":
        ctrl.cancel_draft_input(chat_id, thread_id)
        await ctrl.send_screen(chat_id, thread_id, build_status_screen(ctrl, user_id=user_id))
        return True

    if cmd == "/update":
        ctrl.cancel_draft_input(chat_id, thread_id)
        res = await ctrl.release_checker.check(force=True)
        screen = render_update_screen(
            res,
            install_kind=detect_install_kind(),
            active_turns=ctrl.total_active_tasks(),
            allow_self_apply=ctrl.cfg.update_allow_self_apply,
            locale=loc,
        )
        await ctrl.send_screen(chat_id, thread_id, screen)
        return True

    if cmd == "/access":
        ctrl.cancel_draft_input(chat_id, thread_id)
        screen = render_access_menu(
            ctrl.user_store.list_users(),
            guest_enabled=ctrl.cfg.guest_enabled,
            active_invites=ctrl.auth.count_active_invites(),
            update_tag=ctrl.available_update_tag(),
            locale=loc,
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
        active_host = ctrl.chat_host_id(chat_id, thread_id, user_id=user_id)
        groups = ctrl.project_groups_for_host(active_host)
        body, kb = render_blank_wizard(draft, groups=groups, locale=loc)
        mid = await send_topic_message(ctrl.tg, chat_id, body, thread_id=thread_id, reply_markup=kb)
        draft.menu_message_id = mid
        return True

    if cmd == "/help":
        ctrl.cancel_draft_input(chat_id, thread_id)
        kb = InlineKeyboardBuilder().row(*back_row(locale=loc)).build()
        await ctrl.send_screen(
            chat_id, thread_id, (help_html(is_guest=not is_owner, locale=loc), kb)
        )
        return True

    if cmd == "/host":
        ctrl.cancel_draft_input(chat_id, thread_id)
        if arg:
            want = arg.strip().lower()
            matched = next(
                (
                    b
                    for b in ctrl.hosts.all_hosts()
                    if b.host_id.lower() == want or b.display_label.lower() == want
                ),
                None,
            )
            if matched is not None:
                ctrl.set_chat_host_id(chat_id, thread_id, matched.host_id)
            else:
                await send_topic_message(
                    ctrl.tg,
                    chat_id,
                    f"⚠️ {escape_html(t('hosts.toast_not_found', locale=loc))}: "
                    f"<code>{escape_html(arg.strip()[:40])}</code>",
                    thread_id=thread_id,
                )
        await ctrl.send_screen(
            chat_id, thread_id, build_hosts_screen(ctrl, chat_id, thread_id, user_id=user_id)
        )
        return True

    if cmd == "/new":
        ctrl.cancel_draft_input(chat_id, thread_id)
        if arg:
            tokens = arg.split()
            active_host = ctrl.chat_host_id(chat_id, thread_id, user_id=user_id)
            backend = ctrl.hosts.require(active_host)
            refs = tuple(
                [
                    await backend.transport.resolve_dir(tok[4:])
                    for tok in tokens[1:]
                    if tok.startswith("ref:")
                ]
            )
            cwd = await backend.transport.resolve_dir(tokens[0], create_if_new=True)
            await ctrl.open_new_session(
                chat_id, thread_id, cwd, refs, announce=True, user_id=user_id, host_id=active_host
            )
        else:
            await ctrl.send_screen(
                chat_id,
                thread_id,
                await ctrl.build_projects_screen_async(chat_id, thread_id, user_id=user_id),
            )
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
            chat_id,
            thread_id,
            await ctrl.build_artifacts_screen_async(chat_id, thread_id, user_id=user_id),
        )
        return True

    if cmd in ("/model", "/effort", "/quota"):
        ctrl.cancel_draft_input(chat_id, thread_id)
        screen = (
            await ctrl.build_models_screen(chat_id, thread_id, user_id=user_id)
            if cmd == "/model"
            else await ctrl.build_efforts_screen(chat_id, thread_id, user_id=user_id)
            if cmd == "/effort"
            else await ctrl.build_quota_screen(
                user_id=user_id, chat_id=chat_id, thread_id=thread_id
            )
        )
        await ctrl.send_screen(chat_id, thread_id, screen)
        return True

    if cmd == "/cancel":
        await ctrl.cancel_turn(chat_id, thread_id, user_id=user_id)
        return True

    if cmd == "/close":
        ctrl.cancel_draft_input(chat_id, thread_id)
        rec = ctrl.store.get(chat_id, thread_id)
        if rec is None:
            await send_topic_message(
                ctrl.tg, chat_id, t("common.no_active_session", locale=loc), thread_id=thread_id
            )
        else:
            lbl = session_display_label(ctrl.projects_root_for(rec.host_id), rec, locale=loc)
            await ctrl.send_screen(chat_id, thread_id, render_close_confirm(lbl, locale=loc))
        return True

    return False
