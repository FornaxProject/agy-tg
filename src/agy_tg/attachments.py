"""Zero-Trust outbound file/media delivery and inbound document downloads."""

from __future__ import annotations

import json
import mimetypes
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import structlog

from agy_tg.config import Settings
from agy_tg.i18n import t
from agy_tg.store import SessionRecord
from agy_tg.tg_kit.client import TelegramApiError, TelegramClient
from agy_tg.tg_kit.markup import InlineKeyboardBuilder

log = structlog.get_logger(__name__)

IMAGE_EXTS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp"})
DOCUMENT_EXTS: frozenset[str] = frozenset(
    {
        ".pdf",
        ".md",
        ".txt",
        ".csv",
        ".json",
        ".yaml",
        ".yml",
        ".zip",
        ".tar",
        ".gz",
        ".html",
        ".svg",
        ".docx",
        ".xlsx",
    }
)
MAX_PHOTO_BYTES = 10 * 1024 * 1024
MAX_DOC_BYTES = 20 * 1024 * 1024

_BLOCKED_NAMES: frozenset[str] = frozenset(
    {".env", "env", "id_ed25519", "id_rsa", "authorized_keys", "antigravity-oauth-token"}
)
_BLOCKED_PARTS: frozenset[str] = frozenset({".ssh", ".gnupg", ".config", ".aws", ".git"})

_FILE_LINK_RE = re.compile(r"!?\[[^\]]*\]\(file://([^)\s#]+)(?:#[^)\s]*)?\)")
_MD_IMG_ABS_RE = re.compile(r"!\[[^\]]*\]\((/[^)\s]+)\)")
_BACKTICK_ABS_RE = re.compile(r"`(/[^`\n]+?\.[a-zA-Z0-9]{2,5})`")


def guest_brain_root(settings: Settings) -> Path:
    """Return isolated Antigravity brain root for guest_acp sessions."""
    return settings.guest_data_root / ".gemini" / "antigravity-cli" / "brain"


def allowed_roots(
    settings: Settings, rec: SessionRecord, *, is_guest: bool = False
) -> tuple[Path, ...]:
    """Return allowed base directories for outbound attachments of a session."""
    if is_guest:
        candidates = [
            settings.guest_data_root / "users" / str(rec.user_id),
            guest_brain_root(settings) / rec.session_id,
        ]
    else:
        candidates = [
            settings.brain_root / rec.session_id,
            Path(rec.cwd),
            settings.scratch_dir,
            *(Path(d) for d in rec.extra_dirs),
        ]
    resolved: list[Path] = []
    for cand in candidates:
        try:
            if cand.exists():
                resolved.append(cand.resolve())
        except OSError:
            continue
    return tuple(resolved)


def is_safe_path(path: Path, roots: tuple[Path, ...]) -> Path | None:
    """Resolve and validate that path stays inside allowed roots and is not a secret."""
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return None
    if not resolved.is_file():
        return None
    name_low = resolved.name.lower()
    if (
        name_low in _BLOCKED_NAMES
        or name_low.startswith(".env")
        or name_low.endswith(".metadata.json")
    ):
        return None
    if any(part in _BLOCKED_PARTS for part in resolved.parts):
        return None
    if not any(resolved.is_relative_to(root) for root in roots):
        return None
    return resolved


def extract_file_refs(markdown: str) -> list[Path]:
    """Extract ordered, deduplicated absolute file paths referenced in agent Markdown."""
    raw_paths: list[str] = []
    for m in _FILE_LINK_RE.finditer(markdown):
        raw_paths.append(unquote(m.group(1)))
    for m in _MD_IMG_ABS_RE.finditer(markdown):
        raw_paths.append(unquote(m.group(1)))
    for m in _BACKTICK_ABS_RE.finditer(markdown):
        cand = unquote(m.group(1))
        ext = Path(cand).suffix.lower()
        if ext in IMAGE_EXTS or ext in DOCUMENT_EXTS:
            raw_paths.append(cand)

    seen: set[str] = set()
    out: list[Path] = []
    for raw in raw_paths:
        if raw in seen:
            continue
        seen.add(raw)
        out.append(Path(raw))
    return out


def _guess_mime(path: Path) -> str:
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


async def send_file_to_telegram(
    client: TelegramClient,
    chat_id: int,
    path: Path,
    *,
    thread_id: int = 0,
    as_photo: bool = False,
    caption: str = "",
    reply_markup: dict[str, Any] | None = None,
) -> int | None:
    """Upload one local file to Telegram as photo or document."""
    size = path.stat().st_size
    limit = MAX_PHOTO_BYTES if as_photo else MAX_DOC_BYTES
    if size <= 0 or size > limit:
        log.warning("attachment_size_skipped", path=path.name, size=size, as_photo=as_photo)
        return None
    data = path.read_bytes()
    form: dict[str, str] = {"chat_id": str(chat_id)}
    if thread_id > 0:
        form["message_thread_id"] = str(thread_id)
    if caption:
        form["caption"] = caption[:1024]
    if reply_markup is not None:
        form["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)

    method = "sendPhoto" if as_photo else "sendDocument"
    field = "photo" if as_photo else "document"
    res = await client.upload_file(method, form, {field: (path.name, data, _guess_mime(path))})
    log.info("attachment_sent", method=method, filename=path.name, size=size)
    if isinstance(res, dict) and isinstance(res.get("message_id"), int):
        return int(res["message_id"])
    return None


async def send_photo_batch(
    client: TelegramClient,
    chat_id: int,
    photos: list[Path],
    *,
    thread_id: int = 0,
    originals_cb: str | None = None,
    locale: str = "en",
) -> int:
    """Send 1..10 images as Telegram photo(s) with an optional Originals button."""
    valid = [p for p in photos[:10] if 0 < p.stat().st_size <= MAX_PHOTO_BYTES]
    if not valid:
        return 0
    btn_label = (
        t("artifacts.btn_originals_many", locale=locale, count=len(valid))
        if len(valid) > 1
        else t("artifacts.btn_originals_one", locale=locale)
    )
    kb = (
        InlineKeyboardBuilder()
        .row(InlineKeyboardBuilder.callback_button(btn_label, originals_cb))
        .build()
        if originals_cb
        else None
    )
    if len(valid) == 1:
        mid = await send_file_to_telegram(
            client,
            chat_id,
            valid[0],
            thread_id=thread_id,
            as_photo=True,
            caption=valid[0].name,
            reply_markup=kb,
        )
        return 1 if mid is not None else 0

    media_items: list[dict[str, str]] = []
    files: dict[str, tuple[str, bytes, str]] = {}
    for idx, photo in enumerate(valid):
        attach_key = f"f{idx}"
        media_items.append(
            {"type": "photo", "media": f"attach://{attach_key}", "caption": photo.name}
        )
        files[attach_key] = (photo.name, photo.read_bytes(), _guess_mime(photo))
    form: dict[str, str] = {
        "chat_id": str(chat_id),
        "media": json.dumps(media_items, ensure_ascii=False),
    }
    if thread_id > 0:
        form["message_thread_id"] = str(thread_id)
    try:
        await client.upload_file("sendMediaGroup", form, files)
        log.info("attachment_media_group_sent", count=len(valid))
    except TelegramApiError:
        log.warning("media_group_fallback_single", count=len(valid))
        for photo in valid:
            await send_file_to_telegram(
                client, chat_id, photo, thread_id=thread_id, as_photo=True, caption=photo.name
            )
    if kb is not None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": t("artifacts.preview_compressed_note", locale=locale),
            "parse_mode": "HTML",
            "reply_markup": kb,
        }
        if thread_id > 0:
            payload["message_thread_id"] = thread_id
        await client.call_method("sendMessage", payload)
    return len(valid)
