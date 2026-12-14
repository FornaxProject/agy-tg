"""Session artifact discovery, Telegram browser UI, and callback actions."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from agy_tg.attachments import (
    IMAGE_EXTS,
    MAX_DOC_BYTES,
    allowed_roots,
    is_safe_path,
    is_valid_session_id,
    read_file_nofollow,
    send_bytes_to_telegram,
    send_file_to_telegram,
)
from agy_tg.blank_callbacks import show_screen
from agy_tg.host_types import LOCAL_HOST_ID, session_allowed_roots
from agy_tg.i18n import t
from agy_tg.render import send_markdown_reply, send_topic_message
from agy_tg.tg_kit.markup import CallbackCodec, InlineKeyboardBuilder, escape_html
from agy_tg.ui_menus import LIST_BTN_LIMIT, back_row, styled_btn

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

log = structlog.get_logger(__name__)

CB_ART = CallbackCodec("a")
_PAGE_SIZE = 5
_MAX_VIEW_BYTES = 512 * 1024
_MAX_META_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class ArtifactInfo:
    """Metadata for one artifact file inside a session brain directory."""

    path: Path
    name: str
    size: int
    summary: str = ""
    user_facing: bool = True
    request_feedback: bool = False
    updated_ts: float = 0.0


def artifact_icon(name: str) -> str:
    ext = Path(name).suffix.lower()
    if ext in IMAGE_EXTS:
        return "🖼"
    if ext == ".pdf":
        return "📕"
    if ext == ".md":
        return "📝"
    return "📄"


def format_size(size: int, *, locale: str = "en") -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} {t('artifacts.unit_mb', locale=locale)}"
    if size >= 1024:
        return f"{size / 1024:.0f} {t('artifacts.unit_kb', locale=locale)}"
    return f"{size} {t('artifacts.unit_b', locale=locale)}"


def discover_artifacts(brain_root: Path, session_id: str) -> list[ArtifactInfo]:
    """List top-level user-facing artifacts in the session brain directory."""
    if not is_valid_session_id(session_id):
        return []
    sdir = brain_root / session_id
    if sdir.is_symlink() or not sdir.is_dir():
        return []
    try:
        sdir_resolved = sdir.resolve(strict=True)
    except OSError:
        return []
    items: list[ArtifactInfo] = []
    try:
        entries = list(sdir_resolved.iterdir())
    except OSError:
        return []
    for entry in entries:
        if entry.name.startswith(".") or entry.name.endswith(".metadata.json"):
            continue
        safe = is_safe_path(entry, (sdir_resolved,))
        if safe is None:
            continue
        meta_path = sdir_resolved / f"{safe.name}.metadata.json"
        summary = ""
        user_facing = True
        request_feedback = False
        if not meta_path.is_symlink() and meta_path.is_file():
            try:
                if meta_path.resolve(strict=True).is_relative_to(sdir_resolved):
                    raw_meta = read_file_nofollow(meta_path, max_bytes=_MAX_META_BYTES)
                    meta = json.loads(raw_meta.decode("utf-8"))
                    summary = str(meta.get("summary") or meta.get("Summary") or "").strip()
                    user_facing = bool(meta.get("userFacing", meta.get("UserFacing", True)))
                    request_feedback = bool(
                        meta.get("requestFeedback", meta.get("RequestFeedback", False))
                    )
            except (OSError, ValueError, json.JSONDecodeError):
                pass
        try:
            stat = safe.stat()
        except OSError:
            continue
        items.append(
            ArtifactInfo(
                path=safe,
                name=safe.name,
                size=stat.st_size,
                summary=summary,
                user_facing=user_facing,
                request_feedback=request_feedback,
                updated_ts=stat.st_mtime,
            )
        )
    items.sort(key=lambda item: item.updated_ts, reverse=True)
    return items


def render_artifacts_screen(
    items: list[ArtifactInfo], *, page: int = 0, locale: str = "en"
) -> tuple[str, dict[str, Any]]:
    """Build paginated Telegram screen listing session artifacts."""
    total_pages = max(1, (len(items) + _PAGE_SIZE - 1) // _PAGE_SIZE)
    cur = max(0, min(page, total_pages - 1))
    start = cur * _PAGE_SIZE
    page_items = items[start : start + _PAGE_SIZE]

    lines = [t("artifacts.list_title", locale=locale, count=len(items)), ""]
    if not page_items:
        lines.append(t("artifacts.list_empty", locale=locale))
    else:
        for offset, item in enumerate(page_items):
            num = start + offset + 1
            icon = artifact_icon(item.name)
            size_lbl = format_size(item.size, locale=locale)
            lines.append(f"{num}. {icon} <code>{escape_html(item.name)}</code> ({size_lbl})")
            if item.summary:
                snippet = item.summary[:120] + ("…" if len(item.summary) > 120 else "")
                lines.append(f"   <i>{escape_html(snippet)}</i>")
    if total_pages > 1:
        lines.extend(["", t("artifacts.page_of", locale=locale, cur=cur + 1, total=total_pages)])

    kb = InlineKeyboardBuilder()
    for offset, item in enumerate(page_items):
        idx = start + offset
        row = [
            styled_btn(
                f"⬇️ {item.name}",
                CB_ART.encode("dl", idx),
                limit=26 if item.name.endswith(".md") else LIST_BTN_LIMIT,
            )
        ]
        if item.name.endswith(".md"):
            row.append(
                styled_btn(t("artifacts.btn_read", locale=locale), CB_ART.encode("view", idx))
            )
        kb.row(*row)
    if total_pages > 1:
        nav: list[dict[str, str]] = []
        if cur > 0:
            nav.append(styled_btn("⬅️", CB_ART.encode("list", cur - 1)))
        if cur + 1 < total_pages:
            nav.append(styled_btn("➡️", CB_ART.encode("list", cur + 1)))
        if nav:
            kb.row(*nav)
    kb.row(
        styled_btn(t("menu.refresh", locale=locale), CB_ART.encode("list", cur)),
        *back_row(locale=locale),
    )
    return "\n".join(lines), kb.build()


def render_artifact_card(
    info: ArtifactInfo, idx: int, *, locale: str = "en"
) -> tuple[str, dict[str, Any]]:
    """Build an inline card for a newly created UserFacing Markdown artifact."""
    icon = "📋" if info.request_feedback else "📝"
    heading = t(
        "artifacts.heading_plan" if info.request_feedback else "artifacts.heading_ready",
        locale=locale,
    )
    lines = [
        f"{icon} <b>{heading}</b>",
        t(
            "artifacts.file_row",
            locale=locale,
            name=escape_html(info.name),
            size=format_size(info.size, locale=locale),
        ),
    ]
    if info.summary:
        lines.extend(["", f"<i>{escape_html(info.summary[:350])}</i>"])

    kb = InlineKeyboardBuilder()
    if info.request_feedback:
        kb.row(
            styled_btn(
                t("artifacts.btn_approve", locale=locale),
                CB_ART.encode("approve"),
                style="primary",
            ),
            styled_btn(t("artifacts.btn_revise", locale=locale), CB_ART.encode("revise")),
        )
    kb.row(
        styled_btn(t("artifacts.btn_read_in_chat", locale=locale), CB_ART.encode("view", idx)),
        styled_btn(t("artifacts.btn_download_md", locale=locale), CB_ART.encode("dl", idx)),
    )
    return "\n".join(lines), kb.build()


async def handle_artifact_callback(
    ctrl: BridgeController,
    cb_id: str,
    chat_id: int,
    thread_id: int,
    msg_id: int | None,
    parts: tuple[str, ...],
    *,
    actor_uid: int | None = None,
) -> None:
    """Handle CB_ART callbacks for artifact browsing, downloads, originals, and plan approval."""
    loc = ctrl.locale_for(actor_uid)
    action = parts[0] if parts else "list"

    if action == "orig" and len(parts) > 1:
        batch_id = parts[1]
        meta = ctrl.get_original_batch_meta(batch_id, user_id=actor_uid)
        if meta is None or not meta[1]:
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("artifacts.toast_originals_expired", locale=loc)
            )
            return
        batch_host_id, raw_paths = meta
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("artifacts.toast_sending_originals", locale=loc)
        )
        is_guest = ctrl.is_guest_user(actor_uid)
        rec_orig = ctrl.store.get(chat_id, thread_id)
        if not is_guest and batch_host_id != LOCAL_HOST_ID:
            backend = ctrl.hosts.get(batch_host_id)
            if backend is None:
                return
            r_roots = (
                session_allowed_roots(backend.transport, rec_orig)
                if rec_orig is not None and rec_orig.host_id == batch_host_id
                else (backend.transport.scratch_dir,)
            )
            for raw_p in raw_paths:
                try:
                    data = await backend.transport.read_file(
                        raw_p, allowed_roots=r_roots, max_bytes=MAX_DOC_BYTES
                    )
                except Exception:
                    continue
                fname = Path(raw_p).name
                await send_bytes_to_telegram(
                    ctrl.tg,
                    chat_id,
                    fname,
                    data,
                    thread_id=thread_id,
                    as_photo=False,
                    caption=fname,
                )
            return
        if rec_orig is not None and (
            not is_guest or actor_uid is None or rec_orig.user_id == actor_uid
        ):
            roots = allowed_roots(ctrl.cfg, rec_orig, is_guest=is_guest)
        elif is_guest and actor_uid is not None:
            g_dir = ctrl.cfg.guest_data_root / "users" / str(actor_uid)
            roots = (g_dir.resolve(),) if g_dir.exists() else ()
        else:
            roots = (ctrl.cfg.scratch_dir.resolve(),) if ctrl.cfg.scratch_dir.exists() else ()
        for raw_p in raw_paths:
            safe = is_safe_path(Path(raw_p), roots)
            if safe is not None:
                await send_file_to_telegram(
                    ctrl.tg, chat_id, safe, thread_id=thread_id, as_photo=False, caption=safe.name
                )
        return

    if action == "approve":
        await ctrl.tg.answer_callback_query(cb_id, text=t("artifacts.toast_approved", locale=loc))
        await ctrl.submit_prompt(
            chat_id, thread_id, t("artifacts.approve_prompt", locale=loc), [], user_id=actor_uid
        )
        return

    if action == "revise":
        await ctrl.tg.answer_callback_query(cb_id)
        await send_topic_message(
            ctrl.tg,
            chat_id,
            t("artifacts.revise_prompt", locale=loc),
            thread_id=thread_id,
        )
        return

    rec = ctrl.store.get(chat_id, thread_id)
    if rec is None or (
        actor_uid is not None and not ctrl.auth.is_owner(actor_uid) and rec.user_id != actor_uid
    ):
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("common.no_active_session_toast", locale=loc)
        )
        return
    is_guest = ctrl.is_guest_user(actor_uid)
    is_remote = not is_guest and rec.host_id != LOCAL_HOST_ID
    remote_backend = ctrl.hosts.require(rec.host_id) if is_remote else None
    b_root = ctrl.brain_root_for(actor_uid)
    items = (
        await remote_backend.transport.list_artifacts(rec.session_id)
        if remote_backend is not None
        else discover_artifacts(b_root, rec.session_id)
    )

    if action == "list":
        page = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        text, kb = render_artifacts_screen(items, page=page, locale=loc)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    idx = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else -1
    if not (0 <= idx < len(items)):
        await ctrl.tg.answer_callback_query(cb_id, text=t("artifacts.toast_not_found", locale=loc))
        return
    target = items[idx]
    if remote_backend is not None:
        r_roots = session_allowed_roots(remote_backend.transport, rec)
        if action == "dl":
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("artifacts.toast_sending_file", locale=loc, name=target.name)
            )
            try:
                raw_dl = await remote_backend.transport.read_file(
                    str(target.path), allowed_roots=r_roots, max_bytes=MAX_DOC_BYTES
                )
            except Exception:
                await send_topic_message(
                    ctrl.tg,
                    chat_id,
                    t("artifacts.toast_not_found", locale=loc),
                    thread_id=thread_id,
                )
                return
            await send_bytes_to_telegram(
                ctrl.tg,
                chat_id,
                target.name,
                raw_dl,
                thread_id=thread_id,
                as_photo=False,
                caption=target.name,
            )
            return
        if action == "view":
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("artifacts.toast_opening_file", locale=loc, name=target.name)
            )
            try:
                raw_v = await remote_backend.transport.read_file(
                    str(target.path), allowed_roots=r_roots, max_bytes=_MAX_VIEW_BYTES
                )
            except Exception:
                await send_topic_message(
                    ctrl.tg,
                    chat_id,
                    t("artifacts.toast_not_found", locale=loc),
                    thread_id=thread_id,
                )
                return
            body = raw_v.decode("utf-8", errors="replace")
            header = f"📝 <b>{escape_html(target.name)}</b>"
            await send_markdown_reply(
                ctrl.tg, chat_id, body, header, thread_id=thread_id, locale=loc
            )
            return
        await ctrl.tg.answer_callback_query(cb_id)
        return

    sdir = b_root / rec.session_id
    sdir_resolved = (
        sdir.resolve() if is_valid_session_id(rec.session_id) and sdir.is_dir() else None
    )
    safe_target = is_safe_path(target.path, (sdir_resolved,)) if sdir_resolved is not None else None
    if safe_target is None:
        await ctrl.tg.answer_callback_query(cb_id, text=t("artifacts.toast_not_found", locale=loc))
        return

    if action == "dl":
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("artifacts.toast_sending_file", locale=loc, name=target.name)
        )
        await send_file_to_telegram(
            ctrl.tg, chat_id, safe_target, thread_id=thread_id, as_photo=False, caption=target.name
        )
        return

    if action == "view":
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("artifacts.toast_opening_file", locale=loc, name=target.name)
        )
        try:
            raw = await asyncio.to_thread(
                read_file_nofollow, safe_target, max_bytes=_MAX_VIEW_BYTES
            )
        except (OSError, ValueError):
            await send_topic_message(
                ctrl.tg, chat_id, t("artifacts.toast_not_found", locale=loc), thread_id=thread_id
            )
            return
        body = raw.decode("utf-8", errors="replace")
        header = f"📝 <b>{escape_html(target.name)}</b>"
        await send_markdown_reply(ctrl.tg, chat_id, body, header, thread_id=thread_id, locale=loc)
        return

    await ctrl.tg.answer_callback_query(cb_id)
