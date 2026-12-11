"""UI screen builders and model-catalog lookup helpers for BridgeController."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import structlog

from agy_tg.acp_types import ModelChoice, parse_cli_models
from agy_tg.admin_ui import CB_ADMIN
from agy_tg.artifacts import discover_artifacts, render_artifacts_screen
from agy_tg.quota_guard import summarize_guest_usage
from agy_tg.quota_limits import render_guest_quota_html
from agy_tg.turn_runner import CB_STOP
from agy_tg.ui_menus import (
    render_guest_quota_screen,
    render_main_menu,
    render_quota_error,
    render_quota_screen,
)
from agy_tg.ui_pickers import (
    render_efforts_screen,
    render_models_screen,
    render_projects_screen,
    render_sessions_screen,
)

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

log = structlog.get_logger(__name__)
Screen = tuple[str, dict[str, Any]]


def build_artifacts_screen(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    *,
    page: int = 0,
    user_id: int | None = None,
) -> Screen:
    rec = ctrl.store.get(chat_id, thread_id)
    if (
        rec is not None
        and user_id is not None
        and not ctrl.auth.is_owner(user_id)
        and rec.user_id != user_id
    ):
        rec = None
    items = (
        discover_artifacts(ctrl.brain_root_for(user_id), rec.session_id) if rec is not None else []
    )
    return render_artifacts_screen(items, page=page, locale=ctrl.locale_for(user_id))


def build_menu_screen(
    ctrl: BridgeController, chat_id: int, thread_id: int, *, user_id: int | None = None
) -> Screen:
    is_owner = user_id is None or ctrl.auth.is_owner(user_id)
    is_pinned = is_owner and ctrl.store.get_pinned_msg_id(chat_id, thread_id) is not None
    loc = ctrl.locale_for(user_id)
    return render_main_menu(
        projects_root=ctrl.cfg.projects_root,
        rec=ctrl.store.get(chat_id, thread_id),
        models=ctrl.acp.available_models,
        is_busy=ctrl.is_turn_active(chat_id, thread_id),
        thread_id=thread_id,
        stop_cb=CB_STOP.encode(chat_id, thread_id),
        is_owner=is_owner,
        admin_cb=CB_ADMIN.encode("menu") if is_owner else None,
        is_pinned=is_pinned,
        locale=loc,
    )


def build_projects_screen(
    ctrl: BridgeController,
    *,
    group: str = "all",
    page: int = 0,
    user_id: int | None = None,
) -> Screen:
    return render_projects_screen(
        ctrl.refresh_projects(), group=group, page=page, locale=ctrl.locale_for(user_id)
    )


def build_sessions_screen(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    *,
    page: int = 0,
    user_id: int | None = None,
) -> Screen:
    is_owner = not ctrl.is_guest_user(user_id)
    scope_uid = (user_id if user_id is not None else ctrl.auth.owner_id) if is_owner else user_id
    hot = set(ctrl.worker_pool.hot_session_ids())
    if not is_owner and ctrl.guest_pool is not None:
        hot = set(ctrl.guest_pool.hot_session_ids())
    return render_sessions_screen(
        ctrl.cfg.projects_root,
        ctrl.store.list_recent(limit=30, user_id=scope_uid, include_legacy_unowned=is_owner),
        ctrl.store.get(chat_id, thread_id),
        page=page,
        hot_sessions=frozenset(hot),
        is_owner=is_owner,
        locale=ctrl.locale_for(user_id),
    )


async def get_available_models(ctrl: BridgeController) -> list[ModelChoice]:
    """Return cached ACP models, falling back to guest_acp or `agy models` CLI."""
    if ctrl.acp.available_models:
        return ctrl.acp.available_models
    if ctrl.guest_acp is not None and ctrl.guest_acp.available_models:
        ctrl.acp.available_models = list(ctrl.guest_acp.available_models)
        return ctrl.acp.available_models
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            ctrl.cfg.agy_bin,
            "models",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
        if proc.returncode == 0:
            parsed = parse_cli_models(stdout.decode("utf-8", errors="replace"))
            if parsed:
                ctrl.acp.available_models = parsed
                return parsed
    except TimeoutError:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()
        log.warning("agy_models_cli_fallback_timeout")
    except Exception:
        log.warning("agy_models_cli_fallback_failed")
    return ctrl.acp.available_models


async def build_models_screen(
    ctrl: BridgeController, chat_id: int, thread_id: int, *, user_id: int | None = None
) -> Screen:
    rec = await ctrl.ensure_session(chat_id, thread_id, user_id=user_id)
    models = await get_available_models(ctrl)
    return render_models_screen(models, rec.model, rec.effort, locale=ctrl.locale_for(user_id))


async def build_efforts_screen(
    ctrl: BridgeController, chat_id: int, thread_id: int, *, user_id: int | None = None
) -> Screen:
    rec = await ctrl.ensure_session(chat_id, thread_id, user_id=user_id)
    return render_efforts_screen(
        ctrl.acp.available_efforts, rec.model, rec.effort, locale=ctrl.locale_for(user_id)
    )


async def build_quota_screen(
    ctrl: BridgeController,
    *,
    user_id: int | None = None,
    host_id: str | None = None,
    chat_id: int = 0,
    thread_id: int = 0,
) -> Screen:
    loc = ctrl.locale_for(user_id)
    is_guest = ctrl.is_guest_user(user_id)
    try:
        if is_guest and user_id is not None:
            user = ctrl.user_store.get_user(user_id)
            if user is None:
                return render_quota_error(
                    RuntimeError("User profile not found"), locale=loc, is_guest=True
                )
            model_id, _ = ctrl.resolve_model_effort_for_user(None, user_id)
            rows = await ctrl.fetch_guest_quota_rows()
            html = render_guest_quota_html(
                user, model_id, rows, ctrl.user_store, tz_name=ctrl.cfg.timezone, locale=loc
            )
            return render_guest_quota_screen(html, locale=loc)
        eff_host = (
            host_id
            if host_id is not None
            else (ctrl.chat_host_id(chat_id, thread_id, user_id=user_id) if chat_id else "local")
        )
        rows = await ctrl._fetch_quota_rows(host_id=eff_host)
        summary = None
        if eff_host == "local":
            guest_rows = rows
            if ctrl.scheduler.guest_enabled:
                try:
                    guest_rows = await ctrl.fetch_guest_quota_rows()
                except Exception:
                    guest_rows = rows
            summary = summarize_guest_usage(
                ctrl.user_store, guest_rows, default_model=ctrl.cfg.guest_default_model
            )
        return render_quota_screen(
            rows, guest_summary=summary, tz_name=ctrl.cfg.timezone, locale=loc
        )
    except Exception as exc:
        return render_quota_error(exc, locale=loc, is_guest=is_guest)
