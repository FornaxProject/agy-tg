"""Owner-only callback dispatcher for multi-host switching, health refresh, and per-host quotas."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agy_tg.blank_callbacks import show_screen
from agy_tg.host_types import LOCAL_HOST_ID
from agy_tg.i18n import t
from agy_tg.ui_hosts import render_hosts_screen

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController


def build_hosts_screen(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    *,
    return_to: str = "menu",
    user_id: int | None = None,
) -> tuple[str, dict[str, object]]:
    """Render the execution host picker and status card for chat_id/thread_id."""
    active_host = ctrl.chat_host_id(chat_id, thread_id, user_id=user_id)
    backends = ctrl.hosts.all_hosts()
    counts = {b.host_id: ctrl.active_turn_count(b.host_id) for b in backends}
    return render_hosts_screen(
        backends,
        active_host_id=active_host,
        active_counts=counts,
        return_to=return_to,
        locale=ctrl.locale_for(user_id),
    )


async def handle_host_callback(
    ctrl: BridgeController,
    cb_id: str,
    chat_id: int,
    thread_id: int,
    msg_id: int | None,
    parts: tuple[str, ...],
    *,
    actor_uid: int | None = None,
) -> None:
    """Process CB_HOST callbacks (owner-only, fail-closed)."""
    loc = ctrl.locale_for(actor_uid)
    if actor_uid is not None and not ctrl.auth.is_owner(actor_uid):
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("common.owner_only", locale=loc), show_alert=True
        )
        return

    action = parts[0] if parts else "menu"
    if action in ("menu", "proj_pick"):
        ret = "proj" if action == "proj_pick" else "menu"
        text, kb = build_hosts_screen(ctrl, chat_id, thread_id, return_to=ret, user_id=actor_uid)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    if action == "ref":
        ret = parts[1] if len(parts) > 1 and parts[1] in ("menu", "proj") else "menu"
        for backend in ctrl.hosts.remote_hosts():
            if not backend.health.online and ctrl.active_turn_count(backend.host_id) == 0:
                await backend.acp.stop()
                backend.pool.loaded_sessions.clear()
        await ctrl.hosts.refresh_health(LOCAL_HOST_ID)
        await ctrl.hosts.check_remote_health()
        text, kb = build_hosts_screen(ctrl, chat_id, thread_id, return_to=ret, user_id=actor_uid)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id, text=t("hosts.toast_refreshed", locale=loc))
        return

    if action == "reload":
        ret = parts[1] if len(parts) > 1 and parts[1] in ("menu", "proj") else "menu"
        report = await ctrl.reload_hosts()
        text, kb = build_hosts_screen(ctrl, chat_id, thread_id, return_to=ret, user_id=actor_uid)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        if not report.ok:
            toast = t("hosts.toast_reload_err", locale=loc, err=report.error[:80])
        elif report.deferred:
            toast = t("hosts.toast_reload_deferred", locale=loc, hosts=", ".join(report.deferred))
        else:
            toast = t(
                "hosts.toast_reloaded",
                locale=loc,
                added=len(report.added),
                updated=len(report.updated),
                removed=len(report.removed),
            )
        await ctrl.tg.answer_callback_query(cb_id, text=toast, show_alert=not report.ok)
        return

    if action == "set" and len(parts) > 1:
        target_host = parts[1]
        ret = parts[2] if len(parts) > 2 and parts[2] in ("menu", "proj") else "menu"
        if ctrl.hosts.get(target_host) is None:
            await ctrl.tg.answer_callback_query(cb_id, text=t("hosts.toast_not_found", locale=loc))
            return
        backend = ctrl.set_chat_host_id(chat_id, thread_id, target_host)
        if ret == "proj":
            text, kb = await ctrl.build_projects_screen_async(
                chat_id, thread_id, group="all", page=0, user_id=actor_uid
            )
        else:
            text, kb = build_hosts_screen(
                ctrl, chat_id, thread_id, return_to=ret, user_id=actor_uid
            )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("hosts.toast_selected", locale=loc, host=backend.display_label)
        )
        return

    if action == "quota" and len(parts) > 1:
        target_host = parts[1]
        if ctrl.hosts.get(target_host) is None:
            await ctrl.tg.answer_callback_query(cb_id, text=t("hosts.toast_not_found", locale=loc))
            return
        text, kb = await ctrl.build_quota_screen(
            user_id=actor_uid, host_id=target_host, chat_id=chat_id, thread_id=thread_id
        )
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id, text=t("quota.updated_toast", locale=loc))
        return

    await ctrl.tg.answer_callback_query(cb_id)
