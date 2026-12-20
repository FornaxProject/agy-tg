"""Owner turn execution and steering helper (counterpart to guest_runner)."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from agy_tg.acp_types import AcpError
from agy_tg.auth import scrub_sensitive_text
from agy_tg.host_types import LOCAL_HOST_ID
from agy_tg.i18n import t
from agy_tg.questions import QuestionSession
from agy_tg.render import send_topic_message
from agy_tg.tg_kit.markup import escape_html
from agy_tg.turn_runner import build_prompt_blocks, run_agent_turn, steer_prompt
from agy_tg.ui_menus import session_display_label

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

log = structlog.get_logger(__name__)


async def submit_owner_prompt(
    ctrl: BridgeController,
    *,
    chat_id: int,
    thread_id: int,
    text: str,
    photos: list[Any],
    document: dict[str, Any] | None = None,
    extra_photos: list[dict[str, Any]] | None = None,
    extra_documents: list[dict[str, Any]] | None = None,
    user_id: int | None = None,
) -> None:
    """Launch or steer an owner ACP turn on the session's execution host."""
    loc = ctrl.locale_for(user_id)
    try:
        rec = await ctrl.ensure_session(chat_id, thread_id, user_id=user_id)
    except (AcpError, RuntimeError) as exc:
        log.exception(
            "owner_session_prepare_failed",
            chat_id=chat_id,
            thread_id=thread_id,
            error=type(exc).__name__,
        )
        await send_topic_message(
            ctrl.tg,
            chat_id,
            f"❌ <b>{t('common.session_error_title', locale=loc)}</b>\n"
            f"<code>{escape_html(scrub_sensitive_text(str(exc))[:300])}</code>",
            thread_id=thread_id,
        )
        return
    backend = ctrl.hosts.require(rec.host_id)
    upload_fn = (
        None
        if backend.is_local
        else (lambda name, data: backend.transport.upload_file(rec.session_id, name, data))
    )
    try:
        blocks = await build_prompt_blocks(
            client=ctrl.tg,
            settings=ctrl.cfg,
            text=text,
            photos=photos,
            document=document,
            extra_photos=extra_photos,
            extra_documents=extra_documents,
            upload_dir=ctrl.cfg.brain_root / rec.session_id / ".user_uploaded",
            upload_fn=upload_fn,
            locale=loc,
        )
    except Exception as exc:
        if not backend.is_local:
            backend.mark_offline(str(exc))
        await send_topic_message(
            ctrl.tg,
            chat_id,
            f"❌ <b>{t('common.session_error_title', locale=loc)}</b>\n"
            f"<code>{escape_html(scrub_sensitive_text(str(exc))[:300])}</code>",
            thread_id=thread_id,
        )
        return
    key = (chat_id, thread_id)
    owner_timeout = float(max(0, ctrl.cfg.owner_turn_timeout_sec))
    backend.pool.touch_if_loaded(rec.session_id)
    if ctrl.is_turn_active(chat_id, thread_id, session_id=rec.session_id):
        t_task = asyncio.create_task(
            steer_prompt(backend.acp, rec.session_id, blocks, timeout=owner_timeout)
        )
        ctrl._bg_tasks.add(t_task)
        t_task.add_done_callback(ctrl._bg_tasks.discard)
        await send_topic_message(
            ctrl.tg, chat_id, t("common.steering_sent", locale=loc), thread_id=thread_id
        )
        return

    def _store_question(qs: QuestionSession) -> None:
        ctrl.active_questions[key] = qs

    batch_uid = user_id if user_id is not None else (rec.user_id or (ctrl.auth.owner_id or 0))

    def _register_originals(paths: list[Path]) -> str:
        return ctrl.register_original_batch(paths, user_id=batch_uid, host_id=rec.host_id)

    proj_root = Path(backend.transport.projects_root)

    async def _run_tracked() -> None:
        guard_cm = (
            ctrl.quota_guard.track_owner_turn()
            if rec.host_id == LOCAL_HOST_ID
            else contextlib.nullcontext()
        )
        with guard_cm:
            await run_agent_turn(
                tg=ctrl.tg,
                acp=backend.acp,
                settings=ctrl.cfg,
                chat_id=chat_id,
                thread_id=thread_id,
                rec=rec,
                project_label=session_display_label(proj_root, rec, locale=loc),
                blocks=blocks,
                on_questions=_store_question,
                on_register_originals=_register_originals,
                prompt_timeout=owner_timeout,
                on_auth_error=lambda: ctrl.notify_auth_error(
                    "admin" if rec.host_id == LOCAL_HOST_ID else f"admin:{rec.host_id}"
                ),
                transport=backend.transport,
                host_badge=ctrl.host_badge(rec.host_id),
                locale=loc,
                store=ctrl.store,
            )

    task = asyncio.create_task(_run_tracked())
    ctrl.register_active_turn_task(key, task, session_id=rec.session_id, host_id=rec.host_id)
    task.add_done_callback(lambda _done: backend.pool.touch_if_loaded(rec.session_id))
