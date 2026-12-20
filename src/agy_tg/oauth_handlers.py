"""In-bot Google OAuth login/logout message handlers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agy_tg.i18n import t
from agy_tg.render import delete_message_safe, send_topic_message
from agy_tg.ssh_transport import SshTransport
from agy_tg.tg_kit.markup import escape_html

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController


async def remote_oauth_statuses(ctrl: BridgeController) -> list[tuple[str, str, bool]]:
    """Return `(host_id, display_label, authenticated)` for all configured remote SSH hosts."""
    rows: list[tuple[str, str, bool]] = []
    for backend in ctrl.hosts.remote_hosts():
        authed = (
            await backend.transport.oauth_status()
            if isinstance(backend.transport, SshTransport)
            else False
        )
        rows.append((backend.host_id, backend.display_label, authed))
    return rows


async def start_remote_oauth_login(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    host_id: str,
    *,
    locale: str = "en",
) -> tuple[str, str]:
    """Launch `agy acp --login` on a remote SSH host and return `(oauth_url, display_label)`."""
    backend = ctrl.hosts.require(host_id)
    if not isinstance(backend.transport, SshTransport):
        raise RuntimeError(f"Host '{host_id}' does not support SSH OAuth login")
    url = await ctrl.oauth.start_login(
        chat_id,
        thread_id,
        f"host:{host_id}",
        custom_cmd=backend.transport.oauth_login_command(),
        locale=locale,
    )
    return url, backend.display_label


async def logout_oauth_profile(ctrl: BridgeController, profile: str) -> None:
    """Delete OAuth token (local admin, guest, or remote host) and stop its ACP subprocess."""
    if profile.startswith("host:"):
        host_id = profile.removeprefix("host:")
        backend = ctrl.hosts.require(host_id)
        if not isinstance(backend.transport, SshTransport):
            raise RuntimeError(f"Host '{host_id}' does not support SSH OAuth logout")
        await backend.transport.oauth_logout()
        await backend.acp.stop()
        backend.pool.loaded_sessions.clear()
        return
    await ctrl.oauth.logout(profile)
    if profile == "admin":
        await ctrl.acp.stop()
        ctrl.worker_pool.loaded_sessions.clear()
    elif profile == "guest" and ctrl.guest_acp is not None:
        await ctrl.guest_acp.stop()
        ctrl.scheduler.reset_active_guest()
        if ctrl.guest_pool is not None:
            ctrl.guest_pool.loaded_sessions.clear()


async def handle_oauth_reply(
    ctrl: BridgeController,
    msg: dict[str, Any],
    chat_id: int,
    thread_id: int,
    text: str,
    *,
    user_id: int | None = None,
) -> None:
    """Consume an owner's pasted OAuth callback URL/code and immediately delete the message."""
    loc = ctrl.locale_for(user_id if user_id is not None else ctrl.auth.owner_id)
    if isinstance(raw_mid := msg.get("message_id"), int):
        await delete_message_safe(ctrl.tg, chat_id, raw_mid)
    if text.lower() == "/cancel":
        await ctrl.oauth.cancel(chat_id, thread_id)
        await send_topic_message(
            ctrl.tg, chat_id, t("auth.oauth_cancelled", locale=loc), thread_id=thread_id
        )
        return
    ok, profile, detail = await ctrl.oauth.submit_code(chat_id, thread_id, text, locale=loc)
    if ok:
        if profile.startswith("host:"):
            host_id = profile.removeprefix("host:")
            backend = ctrl.hosts.get(host_id)
            lbl = backend.display_label if backend is not None else host_id
            if backend is not None:
                await backend.acp.stop()
                backend.pool.loaded_sessions.clear()
                backend.mark_online()
        elif profile == "admin":
            await ctrl.acp.stop()
            await ctrl.acp.start()
            ctrl.worker_pool.sync_epoch()
            lbl = "Admin"
        elif profile == "guest" and ctrl.guest_acp is not None:
            await ctrl.guest_acp.stop()
            ctrl.scheduler.reset_active_guest()
            if ctrl.guest_pool is not None:
                ctrl.guest_pool.loaded_sessions.clear()
            lbl = "Guest"
        else:
            lbl = profile
        await send_topic_message(
            ctrl.tg,
            chat_id,
            t("auth.oauth_authorized", locale=loc, profile=lbl),
            thread_id=thread_id,
        )
    else:
        await send_topic_message(
            ctrl.tg,
            chat_id,
            f"{t('auth.oauth_error_title', locale=loc)}\n<code>{escape_html(detail)}</code>",
            thread_id=thread_id,
        )
