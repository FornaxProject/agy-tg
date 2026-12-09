"""ACP session lifecycle service (open, resume, close, ensure)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import structlog

from agy_tg.acp_types import AcpError
from agy_tg.blank_callbacks import show_screen
from agy_tg.commands import label_cwd
from agy_tg.guest_models import enforce_guest_model, resolve_model_effort_for_user
from agy_tg.i18n import t
from agy_tg.pinned_status import refresh_pinned_status
from agy_tg.project_blank import build_blank_prompt, scaffold_project
from agy_tg.store import SessionRecord
from agy_tg.worker_pool import is_worker_limit_error

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

log = structlog.get_logger(__name__)


async def open_new_session(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    cwd: str,
    extra_dirs: tuple[str, ...],
    *,
    mode: str = "project",
    title: str | None = None,
    announce: bool = True,
    user_id: int | None = None,
) -> SessionRecord:
    effective_uid = user_id if user_id is not None else (ctrl.auth.owner_id or 0)
    loc = ctrl.locale_for(effective_uid)
    prev = ctrl.store.get(chat_id, thread_id)
    model, effort = resolve_model_effort_for_user(ctrl, prev, user_id)
    prev_sid = prev.session_id if prev else None
    bound_elsewhere = (
        ctrl._is_session_bound_elsewhere(prev_sid, (chat_id, thread_id))
        if prev_sid is not None
        else False
    )
    if ctrl.is_guest_user(user_id) and user_id is not None:
        g_mode = ctrl.guest_session_mode(user_id)
        async with ctrl.scheduler.guest_turn_slot(
            user_id, active_ids_fn=ctrl.active_session_ids, locale=loc
        ) as gpool:
            info = await gpool.acquire_new(
                cwd=cwd,
                extra_dirs=(),
                model=model,
                effort=effort,
                mode=g_mode,
                active_ids=ctrl.active_session_ids(),
                preferred_evict=prev_sid,
                preferred_bound_elsewhere=bound_elsewhere,
                locale=loc,
            )
    else:
        info = await ctrl.scheduler.acquire_admin_new(
            cwd=cwd,
            extra_dirs=extra_dirs,
            model=model,
            effort=effort,
            mode=mode,
            active_ids=ctrl.active_session_ids(),
            preferred_evict=prev_sid,
            preferred_bound_elsewhere=bound_elsewhere,
            locale=loc,
        )
    rec = ctrl.store.upsert(
        chat_id=chat_id,
        thread_id=thread_id,
        session_id=info.session_id,
        cwd=cwd,
        extra_dirs=() if ctrl.is_guest_user(user_id) else extra_dirs,
        model=info.current_model,
        effort=info.current_effort,
        title=title or label_cwd(ctrl.cfg.projects_root, cwd),
        mode=ctrl.guest_session_mode(user_id) if ctrl.is_guest_user(user_id) else mode,
        user_id=effective_uid,
    )
    if announce:
        await ctrl.send_screen(
            chat_id, thread_id, ctrl.build_menu_screen(chat_id, thread_id, user_id=user_id)
        )
    if not ctrl.is_guest_user(user_id):
        await refresh_pinned_status(ctrl, chat_id, thread_id)
    return rec


async def open_chat_session(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    *,
    announce: bool = True,
    user_id: int | None = None,
) -> SessionRecord:
    """Open a general chat session (isolated per-user dir for guests)."""
    if ctrl.is_guest_user(user_id) and user_id is not None:
        cwd = str(ctrl.guest_user_dir(user_id))
    else:
        ctrl.cfg.scratch_dir.mkdir(parents=True, exist_ok=True)
        cwd = str(ctrl.cfg.scratch_dir)
    loc = ctrl.locale_for(user_id)
    return await open_new_session(
        ctrl,
        chat_id,
        thread_id,
        cwd,
        (),
        mode="chat",
        title=t("menu.chat_label", locale=loc),
        announce=announce,
        user_id=user_id,
    )


async def launch_blank_draft(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    msg_id: int | None,
    *,
    user_id: int | None = None,
) -> SessionRecord:
    """Scaffold a new project (when slug is set) or open an incubator session."""
    loc = ctrl.locale_for(user_id if user_id is not None else ctrl.auth.owner_id)
    draft = ctrl.get_or_create_draft(chat_id, thread_id)
    refs = tuple(str(ctrl.resolve_dir(r)) for r in draft.refs)
    is_scaffolded = bool(draft.slug)
    if is_scaffolded:
        dest = await scaffold_project(ctrl.cfg.projects_root, draft)
        rec = await open_new_session(
            ctrl,
            chat_id,
            thread_id,
            str(dest),
            refs,
            mode="project",
            announce=False,
            user_id=user_id,
        )
    else:
        ctrl.cfg.scratch_dir.mkdir(parents=True, exist_ok=True)
        rec = await open_new_session(
            ctrl,
            chat_id,
            thread_id,
            str(ctrl.cfg.scratch_dir),
            refs,
            mode="blank",
            title=t("menu.blank_label", locale=loc),
            announce=False,
            user_id=user_id,
        )
    prompt = build_blank_prompt(draft, is_scaffolded=is_scaffolded, locale=loc)
    ctrl.drafts.pop((chat_id, thread_id), None)
    body, kb = ctrl.build_menu_screen(chat_id, thread_id, user_id=user_id)
    await show_screen(ctrl, chat_id, thread_id, msg_id, body, kb)
    await ctrl.submit_prompt(chat_id, thread_id, prompt, [], user_id=user_id)
    return rec


async def close_current_session(ctrl: BridgeController, chat_id: int, thread_id: int) -> bool:
    rec = ctrl.store.get(chat_id, thread_id)
    if rec is None:
        return False
    pinned_id = ctrl.store.get_pinned_msg_id(chat_id, thread_id)
    if not ctrl._is_session_bound_elsewhere(rec.session_id, (chat_id, thread_id)):
        if ctrl.guest_pool and ctrl.is_guest_user(rec.user_id):
            await ctrl.scheduler.close_guest_session(rec.session_id, owner_uid=rec.user_id)
        else:
            await ctrl.worker_pool.close(rec.session_id)
    ctrl.store.delete(chat_id, thread_id, drop_history=False)
    await refresh_pinned_status(ctrl, chat_id, thread_id, msg_id=pinned_id)
    return True


async def resume_existing_session(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    target: SessionRecord,
    *,
    user_id: int | None = None,
) -> SessionRecord:
    """Bind a historical session to (chat_id, thread_id) and load its ACP worker."""
    prev = ctrl.store.get(chat_id, thread_id)
    prev_sid = prev.session_id if prev and prev.session_id != target.session_id else None
    bound_elsewhere = (
        ctrl._is_session_bound_elsewhere(prev_sid, (chat_id, thread_id))
        if prev_sid is not None
        else False
    )
    loc = ctrl.locale_for(user_id)
    if ctrl.is_guest_user(user_id) and user_id is not None:
        async with ctrl.scheduler.guest_turn_slot(
            user_id,
            active_ids_fn=ctrl.active_session_ids,
            target_session_id=target.session_id,
            locale=loc,
        ) as gpool:
            await gpool.acquire_resume(
                session_id=target.session_id,
                cwd=target.cwd,
                extra_dirs=(),
                active_ids=ctrl.active_session_ids(),
                preferred_evict=prev_sid,
                preferred_bound_elsewhere=bound_elsewhere,
                locale=loc,
            )
            rec = ctrl.store.upsert(
                chat_id=chat_id,
                thread_id=thread_id,
                session_id=target.session_id,
                cwd=target.cwd,
                extra_dirs=(),
                model=target.model,
                effort=target.effort,
                title=target.title,
                mode=target.mode,
                user_id=target.user_id or user_id,
            )
            return await enforce_guest_model(ctrl, rec, user_id)

    await ctrl.scheduler.acquire_admin_resume(
        session_id=target.session_id,
        cwd=target.cwd,
        extra_dirs=target.extra_dirs,
        active_ids=ctrl.active_session_ids(),
        preferred_evict=prev_sid,
        preferred_bound_elsewhere=bound_elsewhere,
        locale=loc,
    )
    rec = ctrl.store.upsert(
        chat_id=chat_id,
        thread_id=thread_id,
        session_id=target.session_id,
        cwd=target.cwd,
        extra_dirs=target.extra_dirs,
        model=target.model,
        effort=target.effort,
        title=target.title,
        mode=target.mode,
        user_id=target.user_id or (user_id if user_id is not None else (ctrl.auth.owner_id or 0)),
    )
    await refresh_pinned_status(ctrl, chat_id, thread_id)
    return rec


async def ensure_session(
    ctrl: BridgeController, chat_id: int, thread_id: int, *, user_id: int | None = None
) -> SessionRecord:
    ctrl.sync_acp_epoch()
    rec = ctrl.store.get(chat_id, thread_id)
    if rec is None:
        return await open_chat_session(ctrl, chat_id, thread_id, announce=False, user_id=user_id)
    if ctrl.worker_pool.is_loaded(rec.session_id):
        ctrl.worker_pool.touch(rec.session_id)
        return await enforce_guest_model(ctrl, rec, user_id)
    try:
        await ctrl.scheduler.acquire_admin_resume(
            session_id=rec.session_id,
            cwd=rec.cwd,
            extra_dirs=rec.extra_dirs,
            active_ids=ctrl.active_session_ids(),
            locale=ctrl.locale_for(user_id),
        )
    except AcpError as exc:
        if is_worker_limit_error(exc):
            raise
        log.warning("acp_resume_failed_creating_fresh", old_session_id=rec.session_id)
        return await open_new_session(
            ctrl,
            chat_id,
            thread_id,
            rec.cwd,
            rec.extra_dirs,
            mode=rec.mode,
            title=rec.title,
            announce=False,
            user_id=user_id,
        )
    return await enforce_guest_model(ctrl, rec, user_id)
