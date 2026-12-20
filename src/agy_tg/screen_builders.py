"""UI screen builders and model-catalog lookup helpers for BridgeController."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from agy_tg.acp_types import ModelChoice
from agy_tg.admin_ui import CB_ADMIN
from agy_tg.artifacts import discover_artifacts, render_artifacts_screen
from agy_tg.host_types import LOCAL_HOST_ID
from agy_tg.quota_guard import summarize_guest_usage
from agy_tg.quota_limits import render_guest_quota_html
from agy_tg.turn_runner import CB_STOP
from agy_tg.ui_hosts import CB_HOST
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


async def build_artifacts_screen_async(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    *,
    page: int = 0,
    user_id: int | None = None,
) -> Screen:
    rec = ctrl.store.get(chat_id, thread_id)
    is_guest = ctrl.is_guest_user(user_id)
    if (
        rec is not None
        and user_id is not None
        and not ctrl.auth.is_owner(user_id)
        and rec.user_id != user_id
    ):
        rec = None
    if rec is None:
        items = []
    elif not is_guest and rec.host_id != LOCAL_HOST_ID:
        backend = ctrl.hosts.get(rec.host_id)
        if backend is not None:
            try:
                items = await backend.transport.list_artifacts(rec.session_id)
            except Exception:
                items = []
        else:
            items = []
    else:
        items = discover_artifacts(ctrl.brain_root_for(user_id), rec.session_id)
    return render_artifacts_screen(items, page=page, locale=ctrl.locale_for(user_id))


def build_menu_screen(
    ctrl: BridgeController, chat_id: int, thread_id: int, *, user_id: int | None = None
) -> Screen:
    is_owner = user_id is None or ctrl.auth.is_owner(user_id)
    is_pinned = is_owner and ctrl.store.get_pinned_msg_id(chat_id, thread_id) is not None
    loc = ctrl.locale_for(user_id)
    rec = ctrl.store.get(chat_id, thread_id)
    chat_host_id = (
        ctrl.chat_host_id(chat_id, thread_id, user_id=user_id) if is_owner else LOCAL_HOST_ID
    )
    active_host_id = (
        (rec.host_id if rec is not None else chat_host_id) if is_owner else LOCAL_HOST_ID
    )
    backend = ctrl.hosts.get(active_host_id) or ctrl.hosts.local
    models = backend.acp.available_models or ctrl.acp.available_models
    host_label = ctrl.host_badge(active_host_id) if is_owner else ""
    next_host_label = (
        ctrl.host_badge(chat_host_id)
        if is_owner and rec is not None and chat_host_id != rec.host_id
        else ""
    )
    host_cb = CB_HOST.encode("menu") if (is_owner and ctrl.hosts.is_multi_host) else None
    return render_main_menu(
        projects_root=Path(backend.transport.projects_root),
        rec=rec,
        models=models,
        is_busy=ctrl.is_turn_active(chat_id, thread_id),
        thread_id=thread_id,
        stop_cb=CB_STOP.encode(chat_id, thread_id),
        is_owner=is_owner,
        admin_cb=CB_ADMIN.encode("menu") if is_owner else None,
        is_pinned=is_pinned,
        host_label=host_label,
        next_host_label=next_host_label,
        host_cb=host_cb,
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


async def build_projects_screen_async(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    *,
    group: str = "all",
    page: int = 0,
    user_id: int | None = None,
) -> Screen:
    host_id = ctrl.chat_host_id(chat_id, thread_id, user_id=user_id)
    backend = ctrl.hosts.require(host_id)
    projects, online = await ctrl.refresh_projects_for_host(host_id)
    multi = ctrl.hosts.is_multi_host
    return render_projects_screen(
        projects,
        group=group,
        page=page,
        host_label=backend.display_label if multi else "",
        host_online=online,
        host_cb=CB_HOST.encode("proj_pick") if multi else None,
        locale=ctrl.locale_for(user_id),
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
    hot: set[str] = set()
    if is_owner:
        for backend in ctrl.hosts.all_hosts():
            hot.update(backend.pool.hot_session_ids())
    elif ctrl.guest_pool is not None:
        hot = set(ctrl.guest_pool.hot_session_ids())
    multi = is_owner and ctrl.hosts.is_multi_host
    host_labels = {b.host_id: b.display_label for b in ctrl.hosts.all_hosts()} if multi else None
    projects_roots = (
        {b.host_id: Path(b.transport.projects_root) for b in ctrl.hosts.all_hosts()}
        if multi
        else None
    )
    return render_sessions_screen(
        ctrl.cfg.projects_root,
        ctrl.store.list_recent(limit=30, user_id=scope_uid, include_legacy_unowned=is_owner),
        ctrl.store.get(chat_id, thread_id),
        page=page,
        hot_sessions=frozenset(hot),
        is_owner=is_owner,
        host_labels=host_labels,
        projects_roots=projects_roots,
        locale=ctrl.locale_for(user_id),
    )


async def get_available_models(
    ctrl: BridgeController, *, host_id: str = LOCAL_HOST_ID
) -> list[ModelChoice]:
    """Return cached ACP models for host_id, falling back to CLI or local cache."""
    backend = ctrl.hosts.get(host_id) or ctrl.hosts.local
    if backend.acp.available_models:
        return backend.acp.available_models
    if backend.is_local and ctrl.guest_acp is not None and ctrl.guest_acp.available_models:
        backend.acp.available_models = list(ctrl.guest_acp.available_models)
        return backend.acp.available_models
    parsed = await backend.transport.list_cli_models()
    if parsed:
        backend.acp.available_models = parsed
        return parsed
    if not backend.is_local and ctrl.acp.available_models:
        return ctrl.acp.available_models
    return backend.acp.available_models


async def build_models_screen(
    ctrl: BridgeController, chat_id: int, thread_id: int, *, user_id: int | None = None
) -> Screen:
    rec = await ctrl.ensure_session(chat_id, thread_id, user_id=user_id)
    models = await get_available_models(ctrl, host_id=rec.host_id)
    return render_models_screen(models, rec.model, rec.effort, locale=ctrl.locale_for(user_id))


async def build_efforts_screen(
    ctrl: BridgeController, chat_id: int, thread_id: int, *, user_id: int | None = None
) -> Screen:
    rec = await ctrl.ensure_session(chat_id, thread_id, user_id=user_id)
    backend = ctrl.hosts.get(rec.host_id) or ctrl.hosts.local
    return render_efforts_screen(
        backend.acp.available_efforts, rec.model, rec.effort, locale=ctrl.locale_for(user_id)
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
    if is_guest and user_id is not None:
        try:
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
        except Exception as exc:
            return render_quota_error(exc, locale=loc, is_guest=True)

    eff_host = (
        host_id
        if host_id is not None
        else (ctrl.chat_host_id(chat_id, thread_id, user_id=user_id) if chat_id else LOCAL_HOST_ID)
    )
    backend = ctrl.hosts.get(eff_host) or ctrl.hosts.local
    multi = ctrl.hosts.is_multi_host
    host_label = backend.display_label if multi else ""
    host_tabs = (
        [
            (b.display_label, CB_HOST.encode("quota", b.host_id), b.host_id == backend.host_id)
            for b in ctrl.hosts.all_hosts()
        ]
        if multi
        else None
    )
    refresh_cb = CB_HOST.encode("quota", backend.host_id) if multi else None
    try:
        rows = await ctrl._fetch_quota_rows(host_id=backend.host_id)
        summary = None
        if backend.is_local:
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
            rows,
            guest_summary=summary,
            tz_name=ctrl.cfg.timezone,
            host_label=host_label,
            host_tabs=host_tabs,
            refresh_cb=refresh_cb,
            locale=loc,
        )
    except Exception as exc:
        return render_quota_error(
            exc,
            locale=loc,
            is_guest=False,
            host_label=host_label,
            host_tabs=host_tabs,
            refresh_cb=refresh_cb,
        )
