"""FIFO-serialized guest turn execution with isolated workspace, model lock, and 5h/7d quotas."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from agy_tg.acp_types import AcpError, PromptResult
from agy_tg.i18n import SUPPORTED_LOCALES, t
from agy_tg.questions import QuestionSession
from agy_tg.quota_limits import check_guest_quota, record_guest_quota_delta
from agy_tg.render import delete_message_safe, send_topic_message
from agy_tg.store import SessionRecord
from agy_tg.tg_kit.markup import escape_html
from agy_tg.turn_runner import build_prompt_blocks, run_agent_turn
from agy_tg.worker_pool import WorkerPool, is_worker_limit_error

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

log = structlog.get_logger(__name__)


def _guest_session_title(first_text: str, *, locale: str = "en") -> str:
    line = first_text.splitlines()[0].strip() if first_text.strip() else ""
    if not line:
        return t("menu.chat_label", locale=locale)
    return f"💬 {line[:28]}…" if len(line) > 28 else f"💬 {line}"


async def _ensure_guest_session(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    user_id: int,
    gpool: WorkerPool,
    *,
    first_text: str = "",
) -> SessionRecord:
    loc = ctrl.locale_for(user_id)
    rec = ctrl.store.get(chat_id, thread_id)
    req_model, req_effort = ctrl.resolve_model_effort_for_user(rec, user_id)
    user_dir = str(ctrl.guest_user_dir(user_id))
    title = _guest_session_title(first_text, locale=loc)
    g_mode = ctrl.guest_session_mode(user_id)
    if rec is None:
        info = await gpool.acquire_new(
            cwd=user_dir,
            extra_dirs=(),
            model=req_model,
            effort=req_effort,
            mode=g_mode,
            active_ids=ctrl.active_session_ids(),
            locale=loc,
        )
        return ctrl.store.upsert(
            chat_id=chat_id,
            thread_id=thread_id,
            session_id=info.session_id,
            cwd=user_dir,
            extra_dirs=(),
            model=info.current_model,
            effort=info.current_effort,
            title=title,
            mode=g_mode,
            user_id=user_id,
        )
    if not gpool.is_loaded(rec.session_id):
        try:
            await gpool.acquire_resume(
                session_id=rec.session_id,
                cwd=rec.cwd,
                extra_dirs=(),
                active_ids=ctrl.active_session_ids(),
                locale=loc,
            )
        except AcpError as exc:
            if is_worker_limit_error(exc):
                raise
            info = await gpool.acquire_new(
                cwd=user_dir,
                extra_dirs=(),
                model=req_model,
                effort=req_effort,
                mode=g_mode,
                active_ids=ctrl.active_session_ids(),
                locale=loc,
            )
            return ctrl.store.upsert(
                chat_id=chat_id,
                thread_id=thread_id,
                session_id=info.session_id,
                cwd=user_dir,
                extra_dirs=(),
                model=info.current_model,
                effort=info.current_effort,
                title=title,
                mode=g_mode,
                user_id=user_id,
            )
    else:
        gpool.touch(rec.session_id)
    default_titles = {"", *(t("menu.chat_label", locale=c) for c in SUPPORTED_LOCALES)}
    if rec.title in default_titles and first_text.strip():
        rec = ctrl.store.upsert(
            chat_id=rec.chat_id,
            thread_id=rec.thread_id,
            session_id=rec.session_id,
            cwd=rec.cwd,
            extra_dirs=(),
            model=rec.model,
            effort=rec.effort,
            title=title,
            mode=rec.mode,
            user_id=user_id,
        )
    return await ctrl.enforce_guest_model(rec, user_id, acp=ctrl.guest_acp)


async def submit_guest_prompt(
    ctrl: BridgeController,
    *,
    chat_id: int,
    thread_id: int,
    user_id: int,
    text: str,
    photos: list[Any],
    document: dict[str, Any] | None,
    extra_photos: list[dict[str, Any]] | None = None,
    extra_documents: list[dict[str, Any]] | None = None,
) -> None:
    """Queue and execute a guest prompt inside the isolated guest_acp FIFO slot."""
    loc = ctrl.locale_for(user_id)
    if not ctrl.scheduler.guest_enabled or ctrl.guest_acp is None:
        await send_topic_message(
            ctrl.tg,
            chat_id,
            t("guest.disabled_banner", locale=loc),
            thread_id=thread_id,
        )
        return
    key = (chat_id, thread_id)
    if ctrl.is_turn_active(chat_id, thread_id):
        await send_topic_message(
            ctrl.tg,
            chat_id,
            t("guest.wait_active_turn", locale=loc),
            thread_id=thread_id,
        )
        return
    guest_acp = ctrl.guest_acp

    async def _run() -> None:
        queue_msg: list[int | None] = [None]

        async def _on_queued(pos: int) -> None:
            queue_msg[0] = await send_topic_message(
                ctrl.tg,
                chat_id,
                t("guest.queued_pos", locale=loc, pos=pos),
                thread_id=thread_id,
            )

        try:
            existing_rec = ctrl.store.get(chat_id, thread_id)
            async with ctrl.scheduler.guest_turn_slot(
                user_id,
                active_ids_fn=ctrl.active_session_ids,
                on_queued=_on_queued,
                target_session_id=existing_rec.session_id if existing_rec is not None else None,
                locale=loc,
            ) as gpool:
                if queue_msg[0] is not None:
                    await delete_message_safe(ctrl.tg, chat_id, queue_msg[0])
                    queue_msg[0] = None
                guest = ctrl.user_store.get_user(user_id)
                if guest is None or guest.role != "guest":
                    return
                rec = await _ensure_guest_session(
                    ctrl, chat_id, thread_id, user_id, gpool, first_text=text
                )
                overlap_win = ctrl.quota_guard.begin_guest_window()
                before_fetch_ok = True
                try:
                    q_rows = await ctrl.fetch_guest_quota_rows()
                except Exception:
                    q_rows = []
                    before_fetch_ok = False
                q_check = check_guest_quota(
                    user=guest,
                    model_id=rec.model,
                    rows=q_rows,
                    user_store=ctrl.user_store,
                    tz_name=ctrl.cfg.timezone,
                    locale=loc,
                    fetch_failed=not before_fetch_ok,
                )
                if not q_check.allowed:
                    await send_topic_message(
                        ctrl.tg, chat_id, q_check.reason_html, thread_id=thread_id
                    )
                    return
                before_buckets = q_check.before_buckets
                blocks = await build_prompt_blocks(
                    client=ctrl.tg,
                    settings=ctrl.cfg,
                    text=text,
                    photos=photos,
                    document=document,
                    extra_photos=extra_photos,
                    extra_documents=extra_documents,
                    upload_dir=ctrl.guest_user_dir(user_id) / ".uploads",
                    locale=loc,
                )
                ctrl.bind_active_turn_session(key, rec.session_id)

                def _store_q(qs: QuestionSession) -> None:
                    ctrl.active_questions[key] = qs

                def _reg_orig(paths: list[Path]) -> str:
                    return ctrl.register_original_batch(paths, user_id=user_id)

                async def _on_done(res: PromptResult | None) -> None:
                    if ctrl.cfg.shared_quota_account and ctrl.quota_guard.had_owner_overlap(
                        overlap_win
                    ):
                        log.info(
                            "guest_quota_overlap_skipped",
                            user_id=user_id,
                            model=rec.model,
                            tokens=res.total_tokens if res is not None else 0,
                        )
                        return
                    try:
                        after_rows = await ctrl.fetch_guest_quota_rows()
                    except Exception:
                        return
                    deltas = record_guest_quota_delta(
                        user_id=user_id,
                        model_id=rec.model,
                        before_buckets=before_buckets,
                        after_rows=after_rows,
                        tokens=res.total_tokens if res is not None else 0,
                        user_store=ctrl.user_store,
                        before_fetch_ok=before_fetch_ok,
                    )
                    log.info("guest_quota_charged", user_id=user_id, model=rec.model, deltas=deltas)

                await run_agent_turn(
                    tg=ctrl.tg,
                    acp=guest_acp,
                    settings=ctrl.cfg,
                    chat_id=chat_id,
                    thread_id=thread_id,
                    rec=rec,
                    project_label=t("menu.chat_label", locale=loc),
                    blocks=blocks,
                    on_questions=_store_q,
                    on_register_originals=_reg_orig,
                    prompt_timeout=float(ctrl.cfg.guest_turn_timeout_sec),
                    on_turn_finished=_on_done,
                    on_auth_error=lambda: ctrl.notify_auth_error("guest"),
                    is_guest=True,
                    locale=loc,
                    store=ctrl.store,
                )
                gpool.touch_if_loaded(rec.session_id)
        except (RuntimeError, ValueError) as exc:
            safe_msgs = {
                t("guest.disabled_err", locale=loc),
                t("guest.dup_queue_err", locale=loc),
                t("guest.queue_full_err", locale=loc),
                t("guest.busy_slots_err", locale=loc),
                t("turn.file_too_large", locale=loc),
            }
            msg_text = (
                str(exc) if str(exc) in safe_msgs else t("common.guest_internal_error", locale=loc)
            )
            if str(exc) not in safe_msgs:
                log.warning("guest_turn_runtime_error", user_id=user_id, error=type(exc).__name__)
            await send_topic_message(
                ctrl.tg, chat_id, f"⚠️ <b>{escape_html(msg_text)}</b>", thread_id=thread_id
            )
        except Exception:
            log.exception("guest_turn_unexpected_error", user_id=user_id)
            await send_topic_message(
                ctrl.tg,
                chat_id,
                f"⚠️ <b>{escape_html(t('common.guest_internal_error', locale=loc))}</b>",
                thread_id=thread_id,
            )
        finally:
            if queue_msg[0] is not None:
                await delete_message_safe(ctrl.tg, chat_id, queue_msg[0])
                queue_msg[0] = None

    task = asyncio.create_task(_run())
    ctrl.register_active_turn_task(key, task)
