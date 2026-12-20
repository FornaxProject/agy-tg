"""Owner-only Telegram callback handlers for GitHub Release checks and self-update."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import structlog

from agy_tg.blank_callbacks import show_screen
from agy_tg.i18n import t
from agy_tg.render import send_topic_message
from agy_tg.updater_apply import (
    ApplyResult,
    apply_git_update,
    build_pending_marker,
    is_running_under_systemd,
    trigger_systemd_restart,
    write_pending_update,
)
from agy_tg.updater_pkg import apply_package_update
from agy_tg.updater_ui import render_apply_result, render_update_confirm, render_update_screen
from agy_tg.version import detect_install_kind, is_strict_release_tag, resolve_version

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

log = structlog.get_logger(__name__)


async def _show_menu(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    msg_id: int | None,
    *,
    locale: str,
    force_check: bool = False,
) -> tuple[bool, str]:
    res = (
        await ctrl.release_checker.check(force=True)
        if force_check
        else ctrl.release_checker.cached_result()
    )
    text, kb = render_update_screen(
        res,
        install_kind=detect_install_kind(),
        active_turns=ctrl.total_active_tasks(),
        allow_self_apply=ctrl.cfg.update_allow_self_apply,
        locale=locale,
    )
    await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
    if res.error:
        return (False, t("update.toast_check_err", locale=locale, err=res.error[:60]))
    if res.update_available and res.latest is not None:
        return (True, t("update.toast_update_avail", locale=locale, tag=res.latest.tag_name))
    return (True, t("update.toast_up_to_date", locale=locale))


async def handle_update_callback(
    ctrl: BridgeController,
    actor_uid: int,
    cb_id: str,
    chat_id: int,
    thread_id: int,
    msg_id: int | None,
    parts: tuple[str, ...],
) -> None:
    """Dispatch `v:*` self-update callbacks; strictly fail-closed for non-owners."""
    loc = ctrl.locale_for(actor_uid)
    if not ctrl.auth.is_owner(actor_uid):
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("admin.owner_only_alert", locale=loc), show_alert=True
        )
        return

    action = parts[0] if parts else "menu"
    if action == "menu":
        await _show_menu(ctrl, chat_id, thread_id, msg_id, locale=loc, force_check=False)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "chk":
        _, toast = await _show_menu(ctrl, chat_id, thread_id, msg_id, locale=loc, force_check=True)
        await ctrl.tg.answer_callback_query(cb_id, text=toast)
        return

    if action == "ask" and len(parts) > 1 and is_strict_release_tag(parts[1]):
        if not ctrl.cfg.update_allow_self_apply:
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("update.toast_disabled", locale=loc), show_alert=True
            )
            return
        if (busy := ctrl.total_active_tasks()) > 0:
            await ctrl.tg.answer_callback_query(
                cb_id,
                text=t("update.busy_blocked", locale=loc, count=busy),
                show_alert=True,
            )
            return
        text, kb = render_update_confirm(
            current_version=resolve_version(), target_tag=parts[1], locale=loc
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "go" and len(parts) > 1 and is_strict_release_tag(parts[1]):
        tag = parts[1]
        if not ctrl.cfg.update_allow_self_apply:
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("update.toast_disabled", locale=loc), show_alert=True
            )
            return
        if ctrl.update_lock.locked():
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("update.in_progress", locale=loc), show_alert=True
            )
            return
        if (busy := ctrl.total_active_tasks()) > 0:
            await ctrl.tg.answer_callback_query(
                cb_id,
                text=t("update.busy_blocked", locale=loc, count=busy),
                show_alert=True,
            )
            return

        await ctrl.tg.answer_callback_query(cb_id, text=t("update.toast_applying", locale=loc))
        await show_screen(
            ctrl,
            chat_id,
            thread_id,
            msg_id,
            t("update.starting", locale=loc, tag=tag),
            {"inline_keyboard": []},
        )
        async with ctrl.update_lock:
            applied = await ctrl.apply_update_fn(tag)
            will_restart = applied.ok and applied.detail == "applied" and is_running_under_systemd()
            if will_restart:
                marker_path = ctrl.cfg.db_path.parent / "update_pending.json"
                write_pending_update(
                    marker_path,
                    build_pending_marker(applied, chat_id=chat_id, thread_id=thread_id),
                )
            final = ApplyResult(
                ok=applied.ok,
                from_version=applied.from_version,
                target_tag=applied.target_tag,
                rolled_back=applied.rolled_back,
                backup_path=applied.backup_path,
                prev_commit=applied.prev_commit,
                restart_triggered=will_restart,
                detail=applied.detail,
            )
            log.info(
                "self_update_finished",
                ok=final.ok,
                target_tag=final.target_tag,
                rolled_back=final.rolled_back,
                restarted=final.restart_triggered,
                detail=final.detail,
            )
            await send_topic_message(
                ctrl.tg,
                chat_id,
                render_apply_result(final, unit=ctrl.cfg.update_systemd_unit, locale=loc),
                thread_id=thread_id,
            )
            if will_restart:

                async def _deferred_restart() -> None:
                    if ctrl.update_restart_delay_sec > 0:
                        await asyncio.sleep(ctrl.update_restart_delay_sec)
                    ok_r, err_r = await ctrl.restart_service_fn(ctrl.cfg.update_systemd_unit)
                    if not ok_r:
                        log.warning("update_systemd_restart_failed", error=err_r)

                if ctrl.update_restart_delay_sec > 0:
                    ctrl.spawn_bg_task(_deferred_restart())
                else:
                    await _deferred_restart()
        return

    await ctrl.tg.answer_callback_query(cb_id)


async def default_apply_update(ctrl: BridgeController, tag: str) -> ApplyResult:
    """Default production apply hook selecting git checkout vs SHA-256 verified wheel upgrade."""
    if detect_install_kind() == "git_checkout":
        return await apply_git_update(tag, db_path=ctrl.cfg.db_path)
    return await apply_package_update(
        tag,
        repo=ctrl.cfg.update_repo,
        db_path=ctrl.cfg.db_path,
        proxy=ctrl.cfg.proxy,
    )


async def default_restart_service(unit: str) -> tuple[bool, str]:
    """Default production systemd restart hook."""
    return await trigger_systemd_restart(unit)
