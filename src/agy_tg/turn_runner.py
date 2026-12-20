"""Execute one Antigravity ACP turn with clean Telegram progress, artifacts, and questions."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import structlog

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import PromptResult
from agy_tg.attachments import MAX_PHOTO_BYTES
from agy_tg.auth import scrub_sensitive_text
from agy_tg.config import Settings
from agy_tg.host_types import HostTransport
from agy_tg.i18n import t
from agy_tg.image_norm import normalize_for_vision
from agy_tg.oauth_flow import is_auth_error
from agy_tg.questions import (
    QuestionItem,
    QuestionSession,
    parse_questions_from_args,
    render_question_screen,
)
from agy_tg.render import (
    delete_message_safe,
    download_telegram_file_bytes,
    edit_message_safe,
    render_status_html,
    send_markdown_reply,
    send_topic_message,
    stop_keyboard,
)
from agy_tg.store import SessionRecord, SessionStore
from agy_tg.tg_kit.client import TelegramApiError, TelegramClient
from agy_tg.tg_kit.markup import CallbackCodec, escape_html
from agy_tg.turn_delivery import (
    deliver_turn_files,
    download_incoming_document,
    extract_tool_args,
    parse_artifact_meta,
    parse_steps_checklist,
    save_uploaded_bytes,
)

log = structlog.get_logger(__name__)

CB_STOP = CallbackCodec("x")
_RAW_QUESTION_OPTION_RE = re.compile(r"^\s*-\s*\[\d+\]\s+", re.MULTILINE)
_TERMINAL_TOOL_STATUSES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})


async def build_prompt_blocks(
    *,
    client: TelegramClient,
    settings: Settings,
    text: str,
    photos: list[Any],
    document: dict[str, Any] | None = None,
    extra_photos: list[dict[str, Any]] | None = None,
    extra_documents: list[dict[str, Any]] | None = None,
    upload_dir: Path | None = None,
    upload_fn: Callable[[str, bytes], Awaitable[str]] | None = None,
    locale: str = "en",
) -> list[dict[str, Any]]:
    """Convert Telegram text, photo(s), and document(s) into normalized ACP blocks."""
    blocks: list[dict[str, Any]] = []
    if text:
        blocks.append({"type": "text", "text": text})
    target_dir = upload_dir or (settings.scratch_dir / "uploads")

    photo_items: list[dict[str, Any]] = []
    if photos:
        best = photos[-1]
        if isinstance(best, dict) and isinstance(best.get("file_id"), str):
            photo_items.append(best)
    if extra_photos:
        photo_items.extend(
            item
            for item in extra_photos
            if isinstance(item, dict) and isinstance(item.get("file_id"), str)
        )

    for idx, photo_item in enumerate(photo_items, start=1):
        raw = await download_telegram_file_bytes(
            client,
            settings.bot_token.get_secret_value(),
            str(photo_item["file_id"]),
            proxy=settings.proxy,
            max_bytes=MAX_PHOTO_BYTES,
        )
        uid_tag = str(photo_item.get("file_unique_id") or idx)
        saved_path = await save_uploaded_bytes(
            target_dir, f"photo_{uid_tag}.jpg", raw, upload_fn=upload_fn
        )
        norm_bytes, norm_mime = await asyncio.to_thread(
            normalize_for_vision, raw, mime="image/jpeg", from_telegram_photo=True
        )
        blocks.append(
            {
                "type": "image",
                "data": base64.b64encode(norm_bytes).decode("ascii"),
                "mimeType": norm_mime,
            }
        )
        blocks.append(
            {
                "type": "text",
                "text": t("turn.user_sent_image", locale=locale, payload=saved_path),
            }
        )

    doc_items: list[dict[str, Any]] = []
    if document is not None:
        doc_items.append(document)
    if extra_documents:
        doc_items.extend(extra_documents)

    for doc_item in doc_items:
        uploaded = await download_incoming_document(
            client, settings, doc_item, target_dir, upload_fn=upload_fn, locale=locale
        )
        if uploaded.kind == "image" and uploaded.image_bytes is not None:
            blocks.append(
                {
                    "type": "image",
                    "data": base64.b64encode(uploaded.image_bytes).decode("ascii"),
                    "mimeType": uploaded.mime,
                }
            )
            blocks.append(
                {
                    "type": "text",
                    "text": t("turn.user_sent_image", locale=locale, payload=uploaded.saved_path),
                }
            )
        else:
            blocks.append(
                {
                    "type": "text",
                    "text": t(
                        "turn.user_sent_file",
                        locale=locale,
                        payload=uploaded.saved_path,
                        mime=uploaded.mime,
                    ),
                }
            )
    return blocks


async def steer_prompt(
    acp: AcpClient,
    session_id: str,
    blocks: list[dict[str, Any]],
    *,
    timeout: float = 3600.0,
) -> None:
    """Send mid-turn steering input without interrupting the main status loop."""
    try:
        await acp.prompt(session_id, blocks, timeout=timeout)
    except Exception:
        log.exception("acp_steer_error", session_id=session_id)


def _format_timeout_duration(seconds: float, *, locale: str) -> str:
    if seconds <= 0:
        return t("turn.duration_sec", locale=locale, value=0)
    rounded = round(seconds)
    if rounded >= 60 and rounded % 60 == 0:
        return t("turn.duration_min", locale=locale, value=rounded // 60)
    return t("turn.duration_sec", locale=locale, value=rounded)


def _is_acp_question_fallback(text: str, questions: list[QuestionItem]) -> bool:
    stripped = text.strip()
    if not stripped or _RAW_QUESTION_OPTION_RE.search(stripped):
        return True
    return all(q.question in stripped for q in questions)


async def run_agent_turn(
    *,
    tg: TelegramClient,
    acp: AcpClient,
    settings: Settings,
    chat_id: int,
    thread_id: int,
    rec: SessionRecord,
    project_label: str,
    blocks: list[dict[str, Any]],
    ticker_interval_sec: float | None = None,
    on_questions: Callable[[QuestionSession], None] | None = None,
    on_register_originals: Callable[[list[Path]], str] | None = None,
    prompt_timeout: float = 3600.0,
    on_turn_finished: Callable[[PromptResult | None], Awaitable[None]] | None = None,
    on_auth_error: Callable[[], Awaitable[None]] | None = None,
    transport: HostTransport | None = None,
    host_badge: str = "",
    is_guest: bool = False,
    locale: str = "en",
    store: SessionStore | None = None,
) -> None:
    """Run one ACP turn with clean human status, interactive questions, and file delivery."""
    started = time.monotonic()
    current_chunks: list[str] = []
    all_chunks: list[str] = []
    progress_note = ""
    focus_text = ""
    checklist_steps: list[str] = []
    captured_questions: list[QuestionItem] = []
    active_question_call_id: str | None = None
    pre_question_text = ""
    needs_chunk_sep = False
    created_artifacts: dict[Path, tuple[bool, bool, str]] = {}
    last_edit = started
    stop_cb = CB_STOP.encode(chat_id, thread_id)
    display_label = f"[{host_badge}] {project_label}" if host_badge else project_label
    log.info(
        "turn_started",
        session_id=rec.session_id,
        host_id=rec.host_id,
        mode=rec.mode,
        model=rec.model,
        blocks=len(blocks),
    )
    status_id = await send_topic_message(
        tg,
        chat_id,
        render_status_html(
            project_label=display_label,
            model=rec.model,
            effort=rec.effort,
            elapsed_sec=0.0,
            steps=[],
            preview="",
            locale=locale,
        ),
        thread_id=thread_id,
        reply_markup=stop_keyboard(stop_cb, locale=locale),
    )
    if store is not None and status_id is not None:
        with contextlib.suppress(Exception):
            store.record_in_flight(
                chat_id=chat_id,
                thread_id=thread_id,
                message_id=status_id,
                session_id=rec.session_id,
                host_id=rec.host_id,
                label=display_label,
                locale=locale,
            )

    status_task: asyncio.Task[None] | None = None
    status_dirty = False

    async def _push_status() -> None:
        nonlocal last_edit
        if status_id is None:
            return
        now = time.monotonic()
        last_edit = now
        preview = "".join(current_chunks).strip() or progress_note
        try:
            await edit_message_safe(
                tg,
                chat_id,
                status_id,
                render_status_html(
                    project_label=display_label,
                    model=rec.model,
                    effort=rec.effort,
                    elapsed_sec=now - started,
                    steps=checklist_steps,
                    preview=preview,
                    focus=focus_text,
                    locale=locale,
                ),
                reply_markup=stop_keyboard(stop_cb, locale=locale),
            )
        except TelegramApiError as exc:
            log.debug("status_edit_skipped", error=str(exc))

    async def _drain_status() -> None:
        nonlocal status_dirty
        while True:
            status_dirty = False
            await _push_status()
            if not status_dirty:
                return

    def _schedule_status() -> None:
        nonlocal status_task, status_dirty
        if status_id is None:
            return
        status_dirty = True
        if status_task is None or status_task.done():
            status_task = asyncio.create_task(_drain_status())

    async def _on_update(_sid: str, upd: dict[str, Any]) -> None:
        nonlocal progress_note, focus_text, checklist_steps, captured_questions
        nonlocal active_question_call_id, pre_question_text, needs_chunk_sep
        kind = str(upd.get("sessionUpdate", ""))
        if kind == "agent_message_chunk":
            content = upd.get("content")
            piece = (
                content.get("text", "") if isinstance(content, dict) else str(upd.get("text", ""))
            )
            if piece:
                text_piece = str(piece)
                if needs_chunk_sep:
                    if (
                        current_chunks
                        and not current_chunks[-1].endswith(("\n", " "))
                        and not text_piece.startswith(("\n", " "))
                    ):
                        current_chunks.append("\n\n")
                        all_chunks.append("\n\n")
                    needs_chunk_sep = False
                current_chunks.append(text_piece)
                all_chunks.append(text_piece)
        elif kind in ("tool_call", "tool_call_update"):
            name = str(upd.get("name") or "")
            args = extract_tool_args(upd)
            status = str(upd.get("status") or "").lower()
            call_id = str(upd.get("toolCallId") or "")
            if name == "update_focus" or (not name and "focus" in args):
                if val := str(args.get("focus") or "").strip():
                    focus_text = val
                needs_chunk_sep = bool(current_chunks)
            elif name == "update_steps" or (not name and "steps" in args):
                if parsed_steps := parse_steps_checklist(args):
                    checklist_steps = parsed_steps
                needs_chunk_sep = bool(current_chunks)
            elif name == "ask_question" or (not name and "questions" in args):
                if kind == "tool_call" and status not in _TERMINAL_TOOL_STATUSES:
                    if current_chunks:
                        pre_question_text = "".join(current_chunks).strip()
                        progress_note = pre_question_text
                        current_chunks.clear()
                    needs_chunk_sep = False
                    if parsed_q := parse_questions_from_args(args):
                        captured_questions = parsed_q
                        active_question_call_id = call_id or None
                elif kind == "tool_call_update":
                    if status in _TERMINAL_TOOL_STATUSES:
                        if captured_questions and (
                            not active_question_call_id or call_id == active_question_call_id
                        ):
                            captured_questions = []
                            active_question_call_id = None
                            pre_question_text = ""
                    elif (
                        active_question_call_id
                        and call_id == active_question_call_id
                        and (parsed_q := parse_questions_from_args(args))
                    ):
                        captured_questions = parsed_q
            else:
                if current_chunks:
                    progress_note = "".join(current_chunks).strip()
                    current_chunks.clear()
                needs_chunk_sep = False
                if (
                    name == "write_file"
                    and "ArtifactMetadata" in args
                    and (meta := parse_artifact_meta(args)) is not None
                ):
                    key = (
                        meta[0]
                        if transport is not None and not transport.is_local
                        else meta[0].resolve(strict=False)
                    )
                    created_artifacts[key] = (meta[1], meta[2], meta[3])
        if (time.monotonic() - last_edit) >= settings.status_edit_interval_sec:
            _schedule_status()
            await asyncio.sleep(0)

    tick = (
        ticker_interval_sec
        if ticker_interval_sec is not None
        else max(4.0, settings.status_edit_interval_sec * 2.0)
    )

    async def _ticker() -> None:
        while True:
            await asyncio.sleep(tick)
            if (time.monotonic() - last_edit) >= tick * 0.9:
                await _push_status()

    acp.register_listener(rec.session_id, _on_update)
    ticker_task = asyncio.create_task(_ticker()) if status_id is not None and tick > 0 else None
    turn_res: PromptResult | None = None
    try:
        res = await acp.prompt(rec.session_id, blocks, timeout=prompt_timeout)
        turn_res = res
        elapsed = time.monotonic() - started
        if status_id is not None:
            await delete_message_safe(tg, chat_id, status_id)
        meta_parts: list[str] = []
        if host_badge:
            meta_parts.append(f"🖥 {escape_html(host_badge)}")
        meta_parts.extend(
            [f"{escape_html(rec.model)} ({escape_html(rec.effort)})", f"{elapsed:.1f}s"]
        )
        if res.total_tokens:
            cache_info = f" ({res.cached_tokens / 1000:.1f}k cache)" if res.cached_tokens else ""
            meta_parts.append(f"{res.total_tokens / 1000:.1f}k tok{cache_info}")
        footer = f"<i>{' · '.join(meta_parts)}</i>"
        tail_text = "".join(current_chunks).strip()
        final_text = tail_text or "".join(all_chunks).strip()
        if not final_text and is_guest:
            final_text = t("turn.sandbox_aborted_empty", locale=locale)
        elif (
            is_guest
            and not tail_text
            and final_text
            and not captured_questions
            and not created_artifacts
        ):
            final_text = f"{final_text}\n\n{t('turn.sandbox_aborted_tail', locale=locale)}"
        elif not final_text and res.stop_reason == "cancelled":
            final_text = t("turn.stopped", locale=locale)

        if captured_questions:
            if tail_text and not _is_acp_question_fallback(tail_text, captured_questions):
                if pre_question_text and pre_question_text not in tail_text:
                    reply_before_q = f"{pre_question_text}\n\n{tail_text}"
                else:
                    reply_before_q = tail_text
            else:
                reply_before_q = pre_question_text
            if reply_before_q:
                await send_markdown_reply(
                    tg, chat_id, reply_before_q, footer, thread_id=thread_id, locale=locale
                )
            if reply_before_q or created_artifacts:
                await deliver_turn_files(
                    tg=tg,
                    settings=settings,
                    chat_id=chat_id,
                    thread_id=thread_id,
                    rec=rec,
                    final_text=reply_before_q,
                    created_artifacts=created_artifacts,
                    on_register_originals=on_register_originals,
                    transport=transport,
                    is_guest=is_guest,
                    locale=locale,
                )
            qs = QuestionSession(items=tuple(captured_questions), locale=locale)
            q_html, q_kb = render_question_screen(qs, locale=locale)
            qs.message_id = await send_topic_message(
                tg, chat_id, q_html, thread_id=thread_id, reply_markup=q_kb
            )
            if on_questions is not None:
                on_questions(qs)
            log.info(
                "turn_question_rendered",
                session_id=rec.session_id,
                elapsed_s=round(elapsed, 1),
                questions=len(captured_questions),
            )
            return

        await send_markdown_reply(
            tg, chat_id, final_text, footer, thread_id=thread_id, locale=locale
        )
        imgs, docs, arts = await deliver_turn_files(
            tg=tg,
            settings=settings,
            chat_id=chat_id,
            thread_id=thread_id,
            rec=rec,
            final_text=final_text,
            created_artifacts=created_artifacts,
            on_register_originals=on_register_originals,
            transport=transport,
            is_guest=is_guest,
            locale=locale,
        )
        log.info(
            "turn_completed",
            session_id=rec.session_id,
            elapsed_s=round(elapsed, 1),
            tokens=res.total_tokens,
            reply_len=len(final_text),
            images=imgs,
            docs=docs,
            artifacts=arts,
        )
    except asyncio.CancelledError:
        if status_id is not None:
            await delete_message_safe(tg, chat_id, status_id)
        raise
    except TimeoutError:
        log.warning("turn_timed_out", session_id=rec.session_id, timeout_sec=prompt_timeout)
        with contextlib.suppress(Exception):
            await acp.cancel(rec.session_id)
        if status_id is not None:
            await delete_message_safe(tg, chat_id, status_id)
        duration = _format_timeout_duration(prompt_timeout, locale=locale)
        timeout_key = "turn.guest_timeout" if is_guest else "turn.owner_timeout"
        await send_topic_message(
            tg, chat_id, t(timeout_key, locale=locale, duration=duration), thread_id=thread_id
        )
    except Exception as exc:
        log.exception("turn_failed", session_id=rec.session_id)
        if status_id is not None:
            await delete_message_safe(tg, chat_id, status_id)
        if is_guest:
            err_body = t("turn.guest_agent_error", locale=locale)
        else:
            raw_err = str(exc).strip() or type(exc).__name__
            safe_err = scrub_sensitive_text(raw_err)[:500]
            err_body = (
                f"{t('turn.agent_error_title', locale=locale)}\n\n"
                f"<code>{escape_html(safe_err)}</code>"
            )
        await send_topic_message(tg, chat_id, err_body, thread_id=thread_id)
        if on_auth_error is not None and is_auth_error(exc):
            with contextlib.suppress(Exception):
                await on_auth_error()
    finally:
        if ticker_task is not None:
            ticker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await ticker_task
        if status_task is not None:
            status_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await status_task
        acp.unregister_listener(rec.session_id)
        if store is not None and status_id is not None:
            with contextlib.suppress(Exception):
                store.clear_in_flight(chat_id, thread_id, status_id)
        if on_turn_finished is not None:
            with contextlib.suppress(Exception):
                await on_turn_finished(turn_res)
