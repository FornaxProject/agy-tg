"""Session artifact discovery, Telegram browser UI, and callback actions."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from agy_tg.attachments import IMAGE_EXTS, send_file_to_telegram
from agy_tg.blank_callbacks import show_screen
from agy_tg.render import send_markdown_reply, send_topic_message
from agy_tg.tg_kit.markup import CallbackCodec, InlineKeyboardBuilder, escape_html
from agy_tg.ui_menus import LIST_BTN_LIMIT, back_row, styled_btn

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

log = structlog.get_logger(__name__)

CB_ART = CallbackCodec("a")
_PAGE_SIZE = 5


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


def format_size(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} МБ"
    if size >= 1024:
        return f"{size / 1024:.0f} КБ"
    return f"{size} Б"


def discover_artifacts(brain_root: Path, session_id: str) -> list[ArtifactInfo]:
    """List top-level user-facing artifacts in the session brain directory."""
    sdir = brain_root / session_id
    if not sdir.is_dir():
        return []
    items: list[ArtifactInfo] = []
    for entry in sdir.iterdir():
        if not entry.is_file() or entry.name.startswith("."):
            continue
        if entry.name.endswith(".metadata.json"):
            continue
        meta_path = entry.with_name(f"{entry.name}.metadata.json")
        summary = ""
        user_facing = True
        request_feedback = False
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                summary = str(meta.get("summary") or meta.get("Summary") or "").strip()
                user_facing = bool(meta.get("userFacing", meta.get("UserFacing", True)))
                request_feedback = bool(
                    meta.get("requestFeedback", meta.get("RequestFeedback", False))
                )
            except (OSError, json.JSONDecodeError):
                pass
        stat = entry.stat()
        items.append(
            ArtifactInfo(
                path=entry,
                name=entry.name,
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
    items: list[ArtifactInfo], *, page: int = 0
) -> tuple[str, dict[str, Any]]:
    """Build paginated Telegram screen listing session artifacts."""
    total_pages = max(1, (len(items) + _PAGE_SIZE - 1) // _PAGE_SIZE)
    cur = max(0, min(page, total_pages - 1))
    start = cur * _PAGE_SIZE
    page_items = items[start : start + _PAGE_SIZE]

    lines = [f"📄 <b>Артефакты сессии</b> ({len(items)})", ""]
    if not page_items:
        lines.append("<i>В этой сессии пока нет сохранённых артефактов.</i>")
    else:
        for offset, item in enumerate(page_items):
            num = start + offset + 1
            icon = artifact_icon(item.name)
            lines.append(
                f"{num}. {icon} <code>{escape_html(item.name)}</code> ({format_size(item.size)})"
            )
            if item.summary:
                snippet = item.summary[:120] + ("…" if len(item.summary) > 120 else "")
                lines.append(f"   <i>{escape_html(snippet)}</i>")
    if total_pages > 1:
        lines.extend(["", f"<i>Страница {cur + 1} из {total_pages}</i>"])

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
            row.append(styled_btn("👀 Читать", CB_ART.encode("view", idx)))
        kb.row(*row)
    if total_pages > 1:
        nav: list[dict[str, str]] = []
        if cur > 0:
            nav.append(styled_btn("⬅️", CB_ART.encode("list", cur - 1)))
        if cur + 1 < total_pages:
            nav.append(styled_btn("➡️", CB_ART.encode("list", cur + 1)))
        if nav:
            kb.row(*nav)
    kb.row(styled_btn("🔄 Обновить", CB_ART.encode("list", cur)), *back_row())
    return "\n".join(lines), kb.build()


def render_artifact_card(info: ArtifactInfo, idx: int) -> tuple[str, dict[str, Any]]:
    """Build an inline card for a newly created UserFacing Markdown artifact."""
    icon = "📋" if info.request_feedback else "📝"
    heading = "План ожидает одобрения" if info.request_feedback else "Артефакт готов"
    lines = [
        f"{icon} <b>{heading}</b>",
        f"Файл: <code>{escape_html(info.name)}</code> ({format_size(info.size)})",
    ]
    if info.summary:
        lines.extend(["", f"<i>{escape_html(info.summary[:350])}</i>"])

    kb = InlineKeyboardBuilder()
    if info.request_feedback:
        kb.row(
            styled_btn("✅ Одобрить (ДА)", CB_ART.encode("approve"), style="primary"),
            styled_btn("✏️ Замечания", CB_ART.encode("revise")),
        )
    kb.row(
        styled_btn("👀 Читать в чате", CB_ART.encode("view", idx)),
        styled_btn("📄 Скачать .md", CB_ART.encode("dl", idx)),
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
    action = parts[0] if parts else "list"

    if action == "orig" and len(parts) > 1:
        batch_id = parts[1]
        paths = ctrl.get_original_batch(batch_id, user_id=actor_uid)
        if not paths:
            await ctrl.tg.answer_callback_query(cb_id, text="Оригиналы уже недоступны")
            return
        await ctrl.tg.answer_callback_query(cb_id, text="Отправляю оригиналы без сжатия...")
        for path in paths:
            if path.is_file():
                await send_file_to_telegram(
                    ctrl.tg, chat_id, path, thread_id=thread_id, as_photo=False, caption=path.name
                )
        return

    if action == "approve":
        await ctrl.tg.answer_callback_query(cb_id, text="Одобрено — отправляю ДА агенту")
        await ctrl.submit_prompt(chat_id, thread_id, "ДА", [], user_id=actor_uid)
        return

    if action == "revise":
        await ctrl.tg.answer_callback_query(cb_id)
        await send_topic_message(
            ctrl.tg,
            chat_id,
            "✏️ <b>Напиши замечания прямо в чат</b> — агент учтёт их и обновит план.",
            thread_id=thread_id,
        )
        return

    rec = ctrl.store.get(chat_id, thread_id)
    if rec is None or (
        actor_uid is not None and not ctrl.auth.is_owner(actor_uid) and rec.user_id != actor_uid
    ):
        await ctrl.tg.answer_callback_query(cb_id, text="Активной сессии нет")
        return
    items = discover_artifacts(ctrl.brain_root_for(actor_uid), rec.session_id)

    if action == "list":
        page = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        text, kb = render_artifacts_screen(items, page=page)
        await show_screen(ctrl, chat_id, thread_id, msg_id, text, kb)
        await ctrl.tg.answer_callback_query(cb_id)
        return

    idx = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else -1
    if not (0 <= idx < len(items)):
        await ctrl.tg.answer_callback_query(cb_id, text="Артефакт не найден, обновите список")
        return
    target = items[idx]

    if action == "dl":
        await ctrl.tg.answer_callback_query(cb_id, text=f"Отправляю {target.name}...")
        await send_file_to_telegram(
            ctrl.tg, chat_id, target.path, thread_id=thread_id, as_photo=False, caption=target.name
        )
        return

    if action == "view":
        await ctrl.tg.answer_callback_query(cb_id, text=f"Открываю {target.name}...")
        body = target.path.read_text(encoding="utf-8", errors="replace")
        header = f"📝 <b>{escape_html(target.name)}</b>"
        await send_markdown_reply(ctrl.tg, chat_id, body, header, thread_id=thread_id)
        return

    await ctrl.tg.answer_callback_query(cb_id)
