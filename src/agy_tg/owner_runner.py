"""Owner turn execution and steering helper (counterpart to guest_runner)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from agy_tg.acp_types import AcpError
from agy_tg.auth import scrub_sensitive_text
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
    user_id: int | None = None,
) -> None:
    """Launch or steer an owner ACP turn and track active turn lifecycle."""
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
    blocks = await build_prompt_blocks(
        client=ctrl.tg,
        settings=ctrl.cfg,
        text=text,
        photos=photos,
        document=document,
        upload_dir=ctrl.cfg.brain_root / rec.session_id / ".user_uploaded",
        locale=loc,
    )
    key = (chat_id, thread_id)
    ctrl.worker_pool.touch_if_loaded(rec.session_id)
    if ctrl.is_turn_active(chat_id, thread_id):
        t_task = asyncio.create_task(steer_prompt(ctrl.acp, rec.session_id, blocks))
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
        return ctrl.register_original_batch(paths, user_id=batch_uid)

    async def _run_tracked() -> None:
        with ctrl.quota_guard.track_owner_turn():
            await run_agent_turn(
                tg=ctrl.tg,
                acp=ctrl.acp,
                settings=ctrl.cfg,
                chat_id=chat_id,
                thread_id=thread_id,
                rec=rec,
                project_label=session_display_label(ctrl.cfg.projects_root, rec, locale=loc),
                blocks=blocks,
                on_questions=_store_question,
                on_register_originals=_register_originals,
                on_auth_error=lambda: ctrl.notify_auth_error("admin"),
                locale=loc,
            )

    task = asyncio.create_task(_run_tracked())
    ctrl._active_turns[key] = task
    ctrl._active_turn_sessions[key] = rec.session_id

    def _cleanup(done: asyncio.Task[None]) -> None:
        if not done.cancelled() and (exc := done.exception()) is not None:
            log.warning("owner_turn_unhandled_error", error=type(exc).__name__)
        if ctrl._active_turns.get(key) is task:
            ctrl._active_turns.pop(key, None)
            ctrl._active_turn_sessions.pop(key, None)
        ctrl.worker_pool.touch_if_loaded(rec.session_id)
        ctrl.scheduler.notify_turn_finished()

    task.add_done_callback(_cleanup)
