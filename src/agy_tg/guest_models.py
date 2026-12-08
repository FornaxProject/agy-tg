"""Guest model, effort, mode, and sandbox path resolution helpers."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

from agy_tg.acp_client import AcpClient
from agy_tg.store import SessionRecord

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController


def resolve_model_effort_for_user(
    ctrl: BridgeController, prev: SessionRecord | None, user_id: int | None
) -> tuple[str, str]:
    if user_id is not None and not ctrl.auth.is_owner(user_id):
        if (user := ctrl.user_store.get_user(user_id)) is not None:
            return ctrl.auth.effective_model_and_effort(user)
        return ctrl.cfg.guest_default_model, ctrl.cfg.guest_default_effort
    return (
        prev.model if prev else ctrl.cfg.default_model,
        prev.effort if prev else ctrl.cfg.default_effort,
    )


async def enforce_guest_model(
    ctrl: BridgeController,
    rec: SessionRecord,
    user_id: int | None,
    *,
    acp: AcpClient | None = None,
) -> SessionRecord:
    if user_id is None or ctrl.auth.is_owner(user_id):
        return rec
    req_model, req_effort = resolve_model_effort_for_user(ctrl, rec, user_id)
    if rec.model == req_model and rec.effort == req_effort:
        return rec
    target_acp = acp or ctrl.guest_acp
    if target_acp is not None:
        await target_acp.set_model(rec.session_id, req_model, effort=req_effort)
    return ctrl.store.upsert(
        chat_id=rec.chat_id,
        thread_id=rec.thread_id,
        session_id=rec.session_id,
        cwd=rec.cwd,
        extra_dirs=rec.extra_dirs,
        model=req_model,
        effort=req_effort,
        title=rec.title,
        mode=rec.mode,
        user_id=rec.user_id or user_id,
    )


async def sync_guest_session_model(ctrl: BridgeController, target_uid: int) -> None:
    """Apply updated admin-assigned model/effort to a guest's active session immediately."""
    rec = ctrl.store.get(target_uid, 0)
    if rec is None:
        return
    req_model, req_effort = resolve_model_effort_for_user(ctrl, rec, target_uid)
    if (
        ctrl.guest_pool is not None
        and ctrl.guest_acp is not None
        and ctrl.guest_pool.is_loaded(rec.session_id)
    ):
        with contextlib.suppress(Exception):
            await ctrl.guest_acp.set_model(rec.session_id, req_model, effort=req_effort)
    ctrl.store.upsert(
        chat_id=rec.chat_id,
        thread_id=rec.thread_id,
        session_id=rec.session_id,
        cwd=rec.cwd,
        extra_dirs=rec.extra_dirs,
        model=req_model,
        effort=req_effort,
        title=rec.title,
        mode=rec.mode,
        user_id=target_uid,
    )
