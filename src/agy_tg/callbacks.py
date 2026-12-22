"""Inline keyboard callback dispatcher with in-place screen editing for agy-tg."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any

import structlog

from agy_tg.admin_callbacks import handle_admin_callback
from agy_tg.admin_ui import CB_ADMIN
from agy_tg.artifacts import CB_ART, handle_artifact_callback
from agy_tg.auth import scrub_sensitive_text
from agy_tg.blank_callbacks import (
    handle_blank_callback,
    handle_unassigned_callback,
    show_screen,
)
from agy_tg.commands import sync_guest_commands, sync_owner_commands
from agy_tg.host_callbacks import handle_host_callback
from agy_tg.i18n import t
from agy_tg.pinned_status import refresh_pinned_status, toggle_pinned_status
from agy_tg.questions import CB_QUESTION, handle_question_callback
from agy_tg.render import send_topic_message
from agy_tg.status_ui import build_status_screen
from agy_tg.tg_kit.client import TelegramApiError
from agy_tg.tg_kit.markup import escape_html
from agy_tg.turn_runner import CB_STOP
from agy_tg.ui_blank import CB_BLANK, CB_UNASSIGNED, render_blank_wizard
from agy_tg.ui_hosts import CB_HOST
from agy_tg.ui_menus import (
    CB_EFFORT,
    CB_MODEL,
    CB_NAV,
    CB_PROJECT,
    CB_RESUME,
    guest_reply_keyboard,
    render_close_confirm,
    reply_keyboard,
    session_display_label,
)
from agy_tg.updater_callbacks import handle_update_callback
from agy_tg.updater_ui import CB_UPD

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

log = structlog.get_logger(__name__)


_OWNER_ONLY_NAV: frozenset[str] = frozenset(
    {"blank", "proj", "model", "effort", "agent_start", "qcmd", "pin", "status"}
)
_QUICK_COMMANDS: dict[str, str] = {
    "plan": "/plan",
    "fix": "/fix",
    "code-audit": "/code-audit",
}


async def _handle_nav(
    ctrl: BridgeController,
    cb_id: str,
    chat_id: int,
    thread_id: int,
    msg_id: int | None,
    parts: tuple[str, ...],
    *,
    actor_uid: int | None = None,
    is_owner: bool = True,
) -> None:
    loc = ctrl.locale_for(actor_uid)
    action = parts[0] if parts else "menu"
    if not is_owner and action in _OWNER_ONLY_NAV:
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("common.owner_only", locale=loc), show_alert=True
        )
        return
    if action in ("menu", "refresh"):
        ctrl.cancel_draft_input(chat_id, thread_id)
        text, kb = ctrl.build_menu_screen(chat_id, thread_id, user_id=actor_uid)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("callbacks.refreshed", locale=loc) if action == "refresh" else ""
        )
        return

    if action == "status":
        ctrl.cancel_draft_input(chat_id, thread_id)
        text, kb = build_status_screen(ctrl, user_id=actor_uid)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id, text=t("callbacks.refreshed", locale=loc))
        return

    if action == "chat":
        ctrl.cancel_draft_input(chat_id, thread_id)
        await ctrl.tg.answer_callback_query(cb_id, text=t("blank.toast_mode_chat", locale=loc))
        await ctrl.open_chat_session(chat_id, thread_id, announce=False, user_id=actor_uid)
        text, kb = ctrl.build_menu_screen(chat_id, thread_id, user_id=actor_uid)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.flush_pending_prompt(chat_id, thread_id, user_id=actor_uid)
        return

    if action == "blank":
        draft = ctrl.get_or_create_draft(chat_id, thread_id)
        draft.awaiting_input = False
        draft.menu_message_id = msg_id
        active_host = ctrl.chat_host_id(chat_id, thread_id, user_id=actor_uid)
        groups = ctrl.project_groups_for_host(active_host)
        text, kb = render_blank_wizard(draft, groups=groups, locale=loc)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "proj":
        group = parts[1] if len(parts) > 1 else "all"
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        text, kb = await ctrl.build_projects_screen_async(
            chat_id, thread_id, group=group, page=page, user_id=actor_uid
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "sess":
        page = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        text, kb = ctrl.build_sessions_screen(chat_id, thread_id, page=page, user_id=actor_uid)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "art":
        page = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        text, kb = await ctrl.build_artifacts_screen_async(
            chat_id, thread_id, page=page, user_id=actor_uid
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action in ("model", "effort"):
        text, kb = (
            await ctrl.build_models_screen(chat_id, thread_id, user_id=actor_uid)
            if action == "model"
            else await ctrl.build_efforts_screen(chat_id, thread_id, user_id=actor_uid)
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action in ("quota", "quota_ref"):
        text, kb = await ctrl.build_quota_screen(
            user_id=actor_uid, chat_id=chat_id, thread_id=thread_id
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("quota.updated_toast", locale=loc) if action == "quota_ref" else ""
        )
        return

    if action == "close_ask":
        rec = ctrl.store.get(chat_id, thread_id)
        if rec is None:
            text, kb = ctrl.build_menu_screen(chat_id, thread_id, user_id=actor_uid)
            await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("common.no_active_session_toast", locale=loc)
            )
            return
        lbl = session_display_label(ctrl.projects_root_for(rec.host_id), rec, locale=loc)
        text, kb = render_close_confirm(lbl, locale=loc)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "close_ok":
        closed = await ctrl.close_current_session(chat_id, thread_id)
        text, kb = ctrl.build_menu_screen(chat_id, thread_id, user_id=actor_uid)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(
            cb_id,
            text=t(
                "callbacks.session_closed" if closed else "common.no_active_session_toast",
                locale=loc,
            ),
        )
        return

    if action == "agent_start":
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("callbacks.sending_agent_start", locale=loc)
        )
        await ctrl.submit_prompt(chat_id, thread_id, "/start", [], user_id=actor_uid)
        text, kb = ctrl.build_menu_screen(chat_id, thread_id, user_id=actor_uid)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        return

    if action == "qcmd":
        slug = parts[1] if len(parts) > 1 else ""
        prompt_cmd = _QUICK_COMMANDS.get(slug)
        if prompt_cmd is None:
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("callbacks.unknown_command", locale=loc)
            )
            return
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("callbacks.sending_cmd", locale=loc, cmd=prompt_cmd)
        )
        await ctrl.submit_prompt(chat_id, thread_id, prompt_cmd, [], user_id=actor_uid)
        text, kb = ctrl.build_menu_screen(chat_id, thread_id, user_id=actor_uid)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        return

    if action == "pin":
        pinned = await toggle_pinned_status(ctrl, chat_id, thread_id)
        text, kb = ctrl.build_menu_screen(chat_id, thread_id, user_id=actor_uid)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("pinned.pinned_toast" if pinned else "pinned.unpinned_toast", locale=loc)
        )
        return

    if action == "lang":
        uid = actor_uid if actor_uid is not None else (ctrl.auth.owner_id or 0)
        new_loc = ctrl.toggle_user_locale(uid)
        text, kb = ctrl.build_menu_screen(chat_id, thread_id, user_id=uid)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        kb_reply = reply_keyboard(new_loc) if is_owner else guest_reply_keyboard(new_loc)
        with contextlib.suppress(TelegramApiError):
            await send_topic_message(
                ctrl.tg,
                chat_id,
                t("common.lang_switched", locale=new_loc),
                thread_id=thread_id,
                reply_markup=kb_reply,
            )
        if is_owner:
            await sync_owner_commands(ctrl.tg, uid, locale=new_loc)
            await refresh_pinned_status(ctrl, chat_id, thread_id)
        else:
            await sync_guest_commands(ctrl.tg, uid, locale=new_loc)
        await ctrl.tg.answer_callback_query(cb_id, text=t("common.lang_switched", locale=new_loc))
        return

    await ctrl.tg.answer_callback_query(cb_id)


async def dispatch_callback(
    ctrl: BridgeController, cb: dict[str, Any], *, actor_uid: int | None = None
) -> None:
    """Handle inline button presses for menu, admin, blank wizard, selectors, and stop."""
    cb_id = str(cb.get("id", ""))
    data = str(cb.get("data", ""))
    raw_msg = cb.get("message")
    msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else {}
    raw_chat = msg.get("chat")
    chat: dict[str, Any] = raw_chat if isinstance(raw_chat, dict) else {}
    raw_from = cb.get("from")
    from_id = (
        int(raw_from["id"])
        if isinstance(raw_from, dict) and isinstance(raw_from.get("id"), int)
        else None
    )
    uid = (
        actor_uid
        if actor_uid is not None
        else (from_id if from_id is not None else (ctrl.auth.owner_id or 0))
    )
    is_owner = ctrl.auth.is_owner(uid)
    chat_id = int(chat["id"]) if isinstance(chat.get("id"), int) else uid
    raw_tid = msg.get("message_thread_id")
    thread_id = int(raw_tid) if isinstance(raw_tid, int) else 0
    raw_mid = msg.get("message_id")
    msg_id = int(raw_mid) if isinstance(raw_mid, int) else None

    loc = ctrl.locale_for(uid)
    try:
        if (parts := CB_ADMIN.decode(data)) is not None:
            await handle_admin_callback(ctrl, uid, cb_id, chat_id, thread_id, msg_id, parts)
            return

        if (parts := CB_UPD.decode(data)) is not None:
            await handle_update_callback(ctrl, uid, cb_id, chat_id, thread_id, msg_id, parts)
            return

        if (parts := CB_HOST.decode(data)) is not None:
            await handle_host_callback(
                ctrl, cb_id, chat_id, thread_id, msg_id, parts, actor_uid=uid
            )
            return

        if (parts := CB_NAV.decode(data)) is not None:
            await _handle_nav(
                ctrl, cb_id, chat_id, thread_id, msg_id, parts, actor_uid=uid, is_owner=is_owner
            )
            return

        if (parts := CB_BLANK.decode(data)) is not None:
            if not is_owner:
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("common.owner_only", locale=loc), show_alert=True
                )
                return
            await handle_blank_callback(
                ctrl, cb_id, chat_id, thread_id, msg_id, parts, actor_uid=uid
            )
            return

        if (parts := CB_UNASSIGNED.decode(data)) is not None:
            if not is_owner:
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("common.owner_only", locale=loc), show_alert=True
                )
                return
            await handle_unassigned_callback(
                ctrl, cb_id, chat_id, thread_id, msg_id, parts, actor_uid=uid
            )
            return

        if (parts := CB_ART.decode(data)) is not None:
            await handle_artifact_callback(
                ctrl, cb_id, chat_id, thread_id, msg_id, parts, actor_uid=uid
            )
            return

        if (parts := CB_QUESTION.decode(data)) is not None:
            await handle_question_callback(
                ctrl, cb_id, chat_id, thread_id, msg_id, parts, actor_uid=uid
            )
            return

        if parts := CB_PROJECT.decode(data):
            if not is_owner:
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("common.owner_only", locale=loc), show_alert=True
                )
                return
            active_host = ctrl.chat_host_id(chat_id, thread_id, user_id=uid)
            projects = ctrl.cached_projects_for_host(active_host)
            if not projects:
                projects, _ = await ctrl.refresh_projects_for_host(active_host)
            idx = int(parts[0]) if parts[0].isdigit() else -1
            if 0 <= idx < len(projects):
                rel = projects[idx]
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("callbacks.opening_project", locale=loc, rel=rel)
                )
                backend = ctrl.hosts.require(active_host)
                cwd = await backend.transport.resolve_dir(rel)
                await ctrl.open_new_session(
                    chat_id, thread_id, cwd, (), announce=False, user_id=uid, host_id=active_host
                )
                text, kb = ctrl.build_menu_screen(chat_id, thread_id, user_id=uid)
                await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
                await ctrl.flush_pending_prompt(chat_id, thread_id, user_id=uid)
            else:
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("callbacks.list_stale_refresh", locale=loc)
                )
            return

        if parts := CB_MODEL.decode(data):
            if not is_owner:
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("callbacks.model_admin_only", locale=loc), show_alert=True
                )
                return
            idx = int(parts[0]) if parts[0].isdigit() else -1
            rec = await ctrl.ensure_session(chat_id, thread_id, user_id=uid)
            backend = ctrl.hosts.require(rec.host_id)
            models = await ctrl.get_available_models(host_id=rec.host_id)
            if 0 <= idx < len(models):
                choice = models[idx]
                await backend.acp.set_model(rec.session_id, choice.id, effort=rec.effort)
                ctrl.store.upsert(
                    chat_id=chat_id,
                    thread_id=thread_id,
                    session_id=rec.session_id,
                    cwd=rec.cwd,
                    extra_dirs=rec.extra_dirs,
                    model=choice.id,
                    effort=rec.effort,
                    title=rec.title,
                    mode=rec.mode,
                    user_id=rec.user_id or uid,
                    host_id=rec.host_id,
                )
                text, kb = await ctrl.build_models_screen(chat_id, thread_id, user_id=uid)
                await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
                await refresh_pinned_status(ctrl, chat_id, thread_id)
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("admin.toast_model_set", locale=loc, name=choice.name)
                )
            else:
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("admin.toast_model_unavailable", locale=loc)
                )
            return

        if parts := CB_EFFORT.decode(data):
            if not is_owner:
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("callbacks.effort_admin_only", locale=loc), show_alert=True
                )
                return
            effort = parts[0]
            rec = await ctrl.ensure_session(chat_id, thread_id, user_id=uid)
            backend = ctrl.hosts.require(rec.host_id)
            if effort not in backend.acp.available_efforts:
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("admin.toast_invalid_request", locale=loc)
                )
                return
            await backend.acp.set_effort(rec.session_id, rec.model, effort)
            ctrl.store.upsert(
                chat_id=chat_id,
                thread_id=thread_id,
                session_id=rec.session_id,
                cwd=rec.cwd,
                extra_dirs=rec.extra_dirs,
                model=rec.model,
                effort=effort,
                title=rec.title,
                mode=rec.mode,
                user_id=rec.user_id or uid,
                host_id=rec.host_id,
            )
            text, kb = await ctrl.build_efforts_screen(chat_id, thread_id, user_id=uid)
            await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
            await refresh_pinned_status(ctrl, chat_id, thread_id)
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("admin.toast_effort_set", locale=loc, effort=effort)
            )
            return

        if parts := CB_RESUME.decode(data):
            sid = parts[0]
            scope_uid = uid if uid > 0 else ctrl.auth.owner_id
            target = ctrl.store.get_by_session_id(
                sid, user_id=scope_uid, include_legacy_unowned=is_owner
            )
            if target is not None:
                await ctrl.resume_existing_session(chat_id, thread_id, target, user_id=uid)
                text, kb = ctrl.build_menu_screen(chat_id, thread_id, user_id=uid)
                await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("callbacks.session_loaded", locale=loc)
                )
            else:
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("callbacks.session_not_found", locale=loc)
                )
            return

        if parts := CB_STOP.decode(data):
            if len(parts) < 2:
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("admin.toast_invalid_request", locale=loc)
                )
                return
            try:
                stop_chat, stop_tid = int(parts[0]), int(parts[1])
            except ValueError:
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("admin.toast_invalid_request", locale=loc)
                )
                return
            if not is_owner and (stop_chat != uid or stop_tid != 0):
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("callbacks.no_access", locale=loc), show_alert=True
                )
                return
            await ctrl.tg.answer_callback_query(cb_id, text=t("callbacks.stopping", locale=loc))
            await ctrl.cancel_turn(stop_chat, stop_tid, user_id=uid)
            return

        await ctrl.tg.answer_callback_query(cb_id)
    except Exception as exc:
        log.exception("callback_dispatch_failed", data=data)
        if is_owner:
            err_text = scrub_sensitive_text(str(exc))[:300] or exc.__class__.__name__
        else:
            err_text = t("common.guest_internal_error", locale=loc)
        alerted = False
        with contextlib.suppress(TelegramApiError):
            await ctrl.tg.answer_callback_query(
                cb_id,
                text=t("callbacks.error_toast", locale=loc, err=err_text[:150]),
                show_alert=True,
            )
            alerted = True
        if not alerted:
            with contextlib.suppress(TelegramApiError):
                err_html = t("callbacks.action_failed", locale=loc, err=escape_html(err_text))
                await send_topic_message(ctrl.tg, chat_id, err_html, thread_id=thread_id)
