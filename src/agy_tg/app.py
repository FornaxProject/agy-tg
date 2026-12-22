"""Entrypoint, bot-identity profile sync, quota watchdog, and polling loop."""

from __future__ import annotations

import asyncio
import contextlib
import signal
import sys
from pathlib import Path

import structlog

from agy_tg.acp_client import AcpClient
from agy_tg.auth import AuthManager, redact_sensitive_tokens
from agy_tg.commands import clear_default_commands, sync_guest_commands, sync_owner_commands
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.i18n import normalize_locale, t
from agy_tg.permission_guard import GuestPermissionGuard
from agy_tg.quota import QuotaRow, fetch_quota_cmd, format_quota_html
from agy_tg.render import edit_message_safe, send_topic_message
from agy_tg.resources import open_bundled_profile
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramApiError, TelegramClient
from agy_tg.tg_kit.logging import redact_bot_tokens
from agy_tg.tg_kit.markup import escape_html
from agy_tg.tg_kit.polling import PollingConfig, run_polling
from agy_tg.tg_kit.profile import apply_bot_profile
from agy_tg.updater_apply import consume_pending_update
from agy_tg.updater_ui import render_release_alert
from agy_tg.user_store import UserStore
from agy_tg.version import detect_install_kind, normalize_tag, parse_semver, resolve_version

log = structlog.get_logger(__name__)


def _configure_logging() -> None:
    structlog.configure(
        processors=[
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.add_log_level,
            structlog.processors.format_exc_info,
            redact_bot_tokens,
            redact_sensitive_tokens,
            structlog.processors.JSONRenderer(),
        ]
    )


async def _sync_identity(
    cfg: Settings, tg: TelegramClient, *, owner_id: int | None, user_store: UserStore
) -> None:
    if cfg.sync_bot_profile:
        state_path = cfg.db_path.parent / "profile_state.json"
        with open_bundled_profile(cfg.locale) as (profile, avatar_path):
            report = await apply_bot_profile(
                tg,
                profile,
                admin_chat_id=owner_id or 0,
                avatar_path=avatar_path,
                state_path=state_path,
            )
        log.info(
            "bot_profile_synced",
            changed=report.changed,
            unchanged=report.unchanged,
            failed=report.failed,
        )
    else:
        log.info("bot_profile_sync_skipped")
    await clear_default_commands(tg)
    owner_rec = user_store.get_user(owner_id) if owner_id is not None else None
    owner_loc = normalize_locale(
        owner_rec.locale if owner_rec and owner_rec.locale else cfg.locale,
        default=cfg.locale,
    )
    await sync_owner_commands(tg, owner_id, locale=owner_loc)
    for rec in user_store.list_users():
        if rec.role == "guest":
            guest_loc = normalize_locale(rec.locale or cfg.locale, default=cfg.locale)
            await sync_guest_commands(tg, rec.user_id, locale=guest_loc)


async def _quota_watchdog(
    cfg: Settings,
    tg: TelegramClient,
    auth: AuthManager,
    controller: BridgeController,
    stop_event: asyncio.Event,
) -> None:
    """Periodically check independent per-host quotas and alert owner once per low window."""
    alerted: set[tuple[str, str, str, str]] = set()
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=cfg.quota_check_interval_sec)
            break
        except TimeoutError:
            pass
        owner_id = auth.owner_id
        if owner_id is None:
            continue
        owner_rec = auth.user_store.get_user(owner_id)
        owner_loc = normalize_locale(
            owner_rec.locale if owner_rec and owner_rec.locale else cfg.locale,
            default=cfg.locale,
        )
        for backend in controller.hosts.all_hosts():
            if not backend.is_local and not backend.health.online:
                continue
            try:
                rows = await controller._fetch_quota_rows(host_id=backend.host_id)
            except Exception:
                log.warning("quota_watchdog_fetch_failed", host_id=backend.host_id)
                continue
            if len(alerted) > 400:
                active_keys = {(backend.host_id, r.group, r.window, r.reset_iso) for r in rows}
                alerted = {k for k in alerted if k[0] != backend.host_id or k in active_keys}
            low = [r for r in rows if r.remaining_pct <= cfg.quota_warn_pct]
            fresh = [
                r for r in low if (backend.host_id, r.group, r.window, r.reset_iso) not in alerted
            ]
            if not fresh:
                continue
            host_prefix = (
                f"🖥 <b>{escape_html(backend.display_label)}</b>\n"
                if controller.hosts.is_multi_host
                else ""
            )
            try:
                await send_topic_message(
                    tg,
                    owner_id,
                    f"{host_prefix}{t('quota.low_alert_title', locale=owner_loc)}\n\n"
                    + format_quota_html(rows, tz_name=cfg.timezone, locale=owner_loc),
                )
            except TelegramApiError as exc:
                log.warning("quota_watchdog_alert_failed", host_id=backend.host_id, error=str(exc))
            else:
                for r in fresh:
                    alerted.add((backend.host_id, r.group, r.window, r.reset_iso))


async def _host_health_loop(
    cfg: Settings, controller: BridgeController, stop_event: asyncio.Event
) -> None:
    """Periodically probe configured remote hosts without blocking local turns."""
    interval = max(15, cfg.host_health_interval_sec)
    with contextlib.suppress(Exception):
        await controller.hosts.check_remote_health()
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
            break
        except TimeoutError:
            pass
        try:
            await controller.hosts.check_remote_health()
        except Exception:
            log.exception("host_health_loop_failed")


async def _worker_gc_loop(
    cfg: Settings, controller: BridgeController, stop_event: asyncio.Event
) -> None:
    """Periodically evict idle ACP workers to keep RAM usage bounded."""
    interval = max(1, cfg.worker_gc_interval_sec)
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
            break
        except TimeoutError:
            pass
        try:
            await controller.reap_idle_workers()
        except Exception:
            log.exception("worker_gc_failed")


async def _recover_interrupted_turns(tg: TelegramClient, store: SessionStore) -> int:
    """Mark any stale in-flight progress cards left behind by a crash/restart."""
    stale = store.pop_all_in_flight()
    for item in stale:
        msg = t(
            "turn.interrupted_by_restart",
            locale=normalize_locale(item.locale),
            label=escape_html(item.label or item.session_id),
        )
        with contextlib.suppress(TelegramApiError):
            await edit_message_safe(
                tg,
                item.chat_id,
                item.message_id,
                msg,
                reply_markup={"inline_keyboard": []},
            )
    if stale:
        log.info("in_flight_turns_recovered", count=len(stale))
    return len(stale)


async def _notify_pending_update(cfg: Settings, tg: TelegramClient, auth: AuthManager) -> None:
    """Send post-restart confirmation to owner if this boot followed a self-update."""
    pending = consume_pending_update(cfg.db_path.parent / "update_pending.json")
    if pending is None:
        return
    target_chat = pending.chat_id or auth.owner_id
    if target_chat is None:
        return
    owner_rec = auth.user_store.get_user(auth.owner_id) if auth.owner_id is not None else None
    owner_loc = normalize_locale(
        owner_rec.locale if owner_rec and owner_rec.locale else cfg.locale,
        default=cfg.locale,
    )
    cur_ver = resolve_version()
    cur_sv, tgt_sv = parse_semver(cur_ver), parse_semver(pending.target_tag)
    matched = cur_sv is not None and tgt_sv is not None and cur_sv == tgt_sv
    if matched:
        msg = t(
            "update.post_boot_ok",
            locale=owner_loc,
            from_ver=escape_html(normalize_tag(pending.from_version)),
            cur_ver=escape_html(normalize_tag(cur_ver)),
        )
    else:
        bak_name = Path(pending.backup_path).name if pending.backup_path else "—"
        msg = t(
            "update.post_boot_mismatch",
            locale=owner_loc,
            target=escape_html(pending.target_tag),
            cur_ver=escape_html(normalize_tag(cur_ver)),
            backup=escape_html(bak_name),
        )
    with contextlib.suppress(TelegramApiError):
        await send_topic_message(tg, target_chat, msg, thread_id=pending.thread_id)
    log.info("self_update_post_boot", matched=matched, cur_ver=cur_ver, target=pending.target_tag)


async def _update_watchdog(
    cfg: Settings,
    tg: TelegramClient,
    auth: AuthManager,
    controller: BridgeController,
    stop_event: asyncio.Event,
) -> None:
    """Periodically check GitHub Releases and notify the owner once per new stable tag."""
    interval = max(300, cfg.update_check_interval_sec)
    delay = 45.0
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
            break
        except TimeoutError:
            pass
        delay = float(interval)
        owner_id = auth.owner_id
        if owner_id is None:
            continue
        try:
            res = await controller.release_checker.check()
        except Exception:
            log.warning("update_watchdog_check_failed")
            continue
        if not controller.release_checker.should_notify(res) or res.latest is None:
            continue
        owner_rec = auth.user_store.get_user(owner_id)
        owner_loc = normalize_locale(
            owner_rec.locale if owner_rec and owner_rec.locale else cfg.locale,
            default=cfg.locale,
        )
        text, kb = render_release_alert(
            res,
            install_kind=detect_install_kind(),
            allow_self_apply=cfg.update_allow_self_apply,
            locale=owner_loc,
        )
        try:
            await send_topic_message(tg, owner_id, text, reply_markup=kb)
        except TelegramApiError as exc:
            log.warning("update_watchdog_alert_failed", error=str(exc))
        else:
            controller.release_checker.mark_notified(res.latest.tag_name)


async def run() -> None:
    _configure_logging()
    cfg = Settings()
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    store = SessionStore(cfg.db_path)
    user_store = UserStore(store.conn)

    async def _sync_guest_bin_on_update(reason: str) -> None:
        if reason not in ("stale_binary", "binary_updated"):
            return
        proc = await asyncio.create_subprocess_exec(
            "sudo",
            "-n",
            "/usr/local/libexec/agy-guest-ctl",
            "sync-bin",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=30.0)
        log.info("guest_bin_synced_on_update", reason=reason, returncode=proc.returncode)

    acp = AcpClient(
        cfg.agy_bin,
        on_restart=_sync_guest_bin_on_update if cfg.guest_enabled else None,
    )
    guest_acp: AcpClient | None = None
    guest_quota_fetcher = None
    if cfg.guest_enabled:

        def _lookup_owner(session_id: str) -> int | None:
            rec = store.get_by_session_id(session_id, exact_only=True)
            return rec.user_id if rec is not None else None

        def _is_shell_allowed(uid: int) -> bool:
            u = user_store.get_user(uid)
            if u is not None and u.sandbox_shell is not None:
                return u.sandbox_shell
            return cfg.guest_allow_sandbox_shell

        guard = GuestPermissionGuard(
            guest_data_root=cfg.guest_data_root,
            session_owner_lookup=_lookup_owner,
            allow_sandbox_shell=cfg.guest_allow_sandbox_shell,
            shell_allowed_lookup=_is_shell_allowed,
        )
        guest_acp = AcpClient(
            cfg.guest_agy_bin,
            command=("sudo", "-n", "/usr/local/libexec/agy-guest-ctl", "acp"),
            permission_handler=guard.handle,
            on_restart=_sync_guest_bin_on_update,
        )

        async def _fetch_guest_quota() -> list[QuotaRow]:
            return await fetch_quota_cmd(
                ("sudo", "-n", "/usr/local/libexec/agy-guest-ctl", "usage")
            )

        guest_quota_fetcher = _fetch_guest_quota

    async with TelegramClient(cfg.bot_token, proxy=cfg.proxy) as tg:
        me = await tg.call_method("getMe")
        bot_username = str(me.get("username", "")) if isinstance(me, dict) else ""
        auth = AuthManager(
            settings=cfg, store=store, user_store=user_store, bot_username=bot_username
        )
        policy = AccessPolicy(
            allowed_user_ids=frozenset({auth.owner_id} if auth.owner_id is not None else set()),
            admin_user_ids=frozenset({auth.owner_id} if auth.owner_id is not None else set()),
        )
        await _sync_identity(cfg, tg, owner_id=auth.owner_id, user_store=user_store)
        await acp.start()
        if (claim_link := auth.format_claim_link()) is not None:
            sys.stdout.write(f"[agy-tg] FIRST-RUN OWNER CLAIM (TTL 10m): {claim_link}\n")
            sys.stdout.flush()
        log.info(
            "agy_tg_started",
            bot=bot_username or "unknown",
            owner_configured=auth.owner_id is not None,
            guest_enabled=cfg.guest_enabled,
        )

        controller = BridgeController(
            settings=cfg,
            client=tg,
            acp=acp,
            store=store,
            policy=policy,
            auth=auth,
            guest_acp=guest_acp,
            guest_quota_fetcher=guest_quota_fetcher,
        )
        log.info(
            "host_registry_ready",
            hosts=[b.host_id for b in controller.hosts.all_hosts()],
            multi_host=controller.hosts.is_multi_host,
        )
        if hasattr(signal, "SIGHUP"):

            async def _on_sighup() -> None:
                rep = await controller.reload_hosts()
                log.info(
                    "hosts_reloaded_sighup",
                    ok=rep.ok,
                    added=list(rep.added),
                    updated=list(rep.updated),
                    removed=list(rep.removed),
                    deferred=list(rep.deferred),
                    error=rep.error,
                )

            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(
                    signal.SIGHUP, lambda: controller.spawn_bg_task(_on_sighup())
                )
        await _recover_interrupted_turns(tg, store)
        await _notify_pending_update(cfg, tg, auth)
        watchdog = asyncio.create_task(_quota_watchdog(cfg, tg, auth, controller, stop_event))
        update_task = (
            asyncio.create_task(_update_watchdog(cfg, tg, auth, controller, stop_event))
            if cfg.update_check_enabled and cfg.update_check_interval_sec > 0
            else None
        )
        health_task = (
            asyncio.create_task(_host_health_loop(cfg, controller, stop_event))
            if cfg.host_health_interval_sec > 0
            else None
        )
        gc_task = (
            asyncio.create_task(_worker_gc_loop(cfg, controller, stop_event))
            if cfg.worker_idle_ttl_sec > 0 or cfg.guest_idle_shutdown_sec > 0
            else None
        )
        heartbeat_path = cfg.db_path.parent / "heartbeat"

        def _touch_heartbeat() -> None:
            with contextlib.suppress(OSError):
                heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
                heartbeat_path.touch()

        _touch_heartbeat()
        try:
            await run_polling(
                tg,
                controller.handle_update,
                config=PollingConfig(allowed_updates=("message", "callback_query")),
                stop_event=stop_event,
                on_poll_ok=_touch_heartbeat,
            )
        finally:
            watchdog.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watchdog
            if update_task is not None:
                update_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await update_task
            if health_task is not None:
                health_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await health_task
            if gc_task is not None:
                gc_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await gc_task
            await controller.shutdown()
            await controller.hosts.stop_remote_hosts()
            if guest_acp is not None:
                await guest_acp.stop()
            await acp.stop()
            store.close()


def main() -> None:
    from agy_tg.cli import run_cli

    raise SystemExit(run_cli())


if __name__ == "__main__":
    main()
