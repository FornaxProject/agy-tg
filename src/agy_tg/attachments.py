"""Zero-Trust outbound file/media delivery and inbound document downloads."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote

import structlog

from agy_tg.config import Settings
from agy_tg.i18n import t
from agy_tg.image_norm import prepare_telegram_photo_preview
from agy_tg.store import SessionRecord
from agy_tg.tg_kit.client import TelegramApiError, TelegramClient
from agy_tg.tg_kit.markup import InlineKeyboardBuilder

log = structlog.get_logger(__name__)

IMAGE_EXTS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp"})
DELIVERABLE_DOC_EXTS: frozenset[str] = frozenset(
    {".pdf", ".zip", ".tar", ".gz", ".tgz", ".docx", ".xlsx", ".pptx"}
)
ARTIFACT_TEXT_EXTS: frozenset[str] = frozenset(
    {".md", ".txt", ".csv", ".json", ".yaml", ".yml", ".html", ".svg"}
)
DOCUMENT_EXTS: frozenset[str] = DELIVERABLE_DOC_EXTS | ARTIFACT_TEXT_EXTS
_REPO_NOISE_PARTS: frozenset[str] = frozenset({".github", ".gitea"})
_REPO_NOISE_NAMES: frozenset[str] = frozenset(
    {
        "session_state.md",
        "session_log.md",
        "sessions_log.md",
        "roadmap.md",
        "agents.md",
        "gemini.md",
        "claude.md",
        "readme.md",
        "readme.ru.md",
        "changelog.md",
        "taskfile.yml",
        "taskfile.yaml",
        "pyproject.toml",
        "package.json",
        "package-lock.json",
    }
)
_BRAIN_INTERNAL_DIRS: frozenset[str] = frozenset({".system_generated", "scratch", ".user_uploaded"})
MAX_PHOTO_BYTES = 10 * 1024 * 1024
MAX_DOC_BYTES = 20 * 1024 * 1024

_BLOCKED_NAMES: frozenset[str] = frozenset(
    {
        ".env",
        "env",
        "id_ed25519",
        "id_rsa",
        "authorized_keys",
        "antigravity-oauth-token",
        "settings.json",
        "state.db",
    }
)
_BLOCKED_PARTS: frozenset[str] = frozenset({".ssh", ".gnupg", ".config", ".aws", ".git"})
_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def is_valid_session_id(session_id: str) -> bool:
    """Return True when session_id is a safe single path segment without traversal."""
    return (
        bool(session_id)
        and ".." not in session_id
        and bool(_SAFE_SESSION_ID_RE.fullmatch(session_id))
    )


def read_file_nofollow(path: Path, *, max_bytes: int) -> bytes:
    """Read a regular file without following symlinks and enforcing a hard byte limit."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError("Refusing non-regular file")
        if st.st_size > max_bytes:
            raise ValueError(f"File exceeds {max_bytes} byte limit")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            data = fh.read(max_bytes + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(data) > max_bytes:
        raise ValueError(f"File exceeds {max_bytes} byte limit")
    return data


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
    candidates: list[Path] = []
    if is_guest:
        candidates.append(settings.guest_data_root / "users" / str(rec.user_id))
        if is_valid_session_id(rec.session_id):
            candidates.append(guest_brain_root(settings) / rec.session_id)
    else:
        if is_valid_session_id(rec.session_id):
            candidates.append(settings.brain_root / rec.session_id)
        candidates.extend([Path(rec.cwd), settings.scratch_dir, *(Path(d) for d in rec.extra_dirs)])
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
        if path.is_symlink():
            return None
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


def is_auto_attachable_ref(
    path: Path | str,
    *,
    brain_session_dir: Path | str | None,
    mode: str,
) -> bool:
    """Return True when a Markdown-referenced path should be auto-uploaded to Telegram."""
    p = PurePosixPath(str(path))
    name_low = p.name.lower()
    ext = p.suffix.lower()
    if name_low.startswith(".") or name_low.endswith(".metadata.json"):
        return False
    if brain_session_dir is not None:
        bdir = PurePosixPath(str(brain_session_dir))
        if p.is_relative_to(bdir):
            rel = p.relative_to(bdir)
            if any(part in _BRAIN_INTERNAL_DIRS or part.startswith(".") for part in rel.parts[:-1]):
                return False
            return ext in IMAGE_EXTS or ext in DELIVERABLE_DOC_EXTS or ext in ARTIFACT_TEXT_EXTS
    if ext in IMAGE_EXTS or ext in DELIVERABLE_DOC_EXTS:
        return True
    if mode in ("project", "blank"):
        return False
    if any(part.lower() in _REPO_NOISE_PARTS for part in p.parts):
        return False
    if name_low in _REPO_NOISE_NAMES or name_low.startswith(".goreleaser"):
        return False
    return ext in ARTIFACT_TEXT_EXTS


def _guess_mime(path: Path | str) -> str:
    name = path.name if isinstance(path, Path) else path
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


async def send_bytes_to_telegram(
    client: TelegramClient,
    chat_id: int,
    filename: str,
    data: bytes,
    *,
    thread_id: int = 0,
    as_photo: bool = False,
    caption: str = "",
    reply_markup: dict[str, Any] | None = None,
) -> int | None:
    """Upload raw file bytes to Telegram as photo or document."""
    limit = MAX_PHOTO_BYTES if as_photo else MAX_DOC_BYTES
    size = len(data)
    if size <= 0 or size > limit:
        log.warning("attachment_size_skipped", path=filename, size=size, as_photo=as_photo)
        return None
    form: dict[str, str] = {"chat_id": str(chat_id)}
    if thread_id > 0:
        form["message_thread_id"] = str(thread_id)
    if caption:
        form["caption"] = caption[:1024]
    if reply_markup is not None:
        form["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)

    method = "sendPhoto" if as_photo else "sendDocument"
    field = "photo" if as_photo else "document"
    res = await client.upload_file(method, form, {field: (filename, data, _guess_mime(filename))})
    log.info("attachment_sent", method=method, filename=filename, size=size)
    if isinstance(res, dict) and isinstance(res.get("message_id"), int):
        return int(res["message_id"])
    return None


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
    limit = MAX_PHOTO_BYTES if as_photo else MAX_DOC_BYTES
    try:
        data = await asyncio.to_thread(read_file_nofollow, path, max_bytes=limit)
    except (OSError, ValueError):
        log.warning("attachment_read_skipped", path=path.name, as_photo=as_photo)
        return None
    return await send_bytes_to_telegram(
        client,
        chat_id,
        path.name,
        data,
        thread_id=thread_id,
        as_photo=as_photo,
        caption=caption,
        reply_markup=reply_markup,
    )


async def send_photo_bytes_batch(
    client: TelegramClient,
    chat_id: int,
    photos: list[tuple[str, bytes]],
    *,
    thread_id: int = 0,
    originals_cb: str | None = None,
    locale: str = "en",
) -> int:
    """Send 1..10 in-memory images as Telegram photo(s) with an optional Originals button."""
    valid: list[tuple[str, bytes]] = []
    fallback_docs: list[tuple[str, bytes]] = []
    for name, raw in photos[:10]:
        if not raw or len(raw) > MAX_DOC_BYTES:
            continue
        preview = await asyncio.to_thread(prepare_telegram_photo_preview, raw, name)
        if preview is not None:
            valid.append(preview)
        else:
            fallback_docs.append((name, raw))

    sent_docs = 0
    for doc_name, doc_raw in fallback_docs:
        mid = await send_bytes_to_telegram(
            client,
            chat_id,
            doc_name,
            doc_raw,
            thread_id=thread_id,
            as_photo=False,
            caption=doc_name,
        )
        if mid is not None:
            sent_docs += 1

    if not valid:
        return sent_docs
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
        name, raw = valid[0]
        mid = await send_bytes_to_telegram(
            client,
            chat_id,
            name,
            raw,
            thread_id=thread_id,
            as_photo=True,
            caption=name,
            reply_markup=kb,
        )
        return sent_docs + (1 if mid is not None else 0)

    media_items: list[dict[str, str]] = []
    files: dict[str, tuple[str, bytes, str]] = {}
    for idx, (name, raw_bytes) in enumerate(valid):
        attach_key = f"f{idx}"
        media_items.append({"type": "photo", "media": f"attach://{attach_key}", "caption": name})
        files[attach_key] = (name, raw_bytes, _guess_mime(name))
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
        for name, raw_bytes in valid:
            await send_bytes_to_telegram(
                client, chat_id, name, raw_bytes, thread_id=thread_id, as_photo=True, caption=name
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
    return sent_docs + len(valid)


async def send_photo_batch(
    client: TelegramClient,
    chat_id: int,
    photos: list[Path],
    *,
    thread_id: int = 0,
    originals_cb: str | None = None,
    locale: str = "en",
) -> int:
    """Send 1..10 local images as Telegram photo(s) with an optional Originals button."""
    loaded: list[tuple[str, bytes]] = []
    for photo in photos[:10]:
        try:
            if photo.is_symlink():
                continue
            raw_bytes = await asyncio.to_thread(read_file_nofollow, photo, max_bytes=MAX_DOC_BYTES)
        except (OSError, ValueError):
            log.warning("attachment_batch_read_skipped", path=photo.name)
            continue
        if raw_bytes:
            loaded.append((photo.name, raw_bytes))
    return await send_photo_bytes_batch(
        client,
        chat_id,
        loaded,
        thread_id=thread_id,
        originals_cb=originals_cb,
        locale=locale,
    )
