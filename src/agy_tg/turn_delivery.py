"""Post-turn file/artifact delivery and ACP tool-call metadata extractors."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import structlog

from agy_tg.artifacts import ArtifactInfo, discover_artifacts, render_artifact_card
from agy_tg.attachments import (
    IMAGE_EXTS,
    MAX_DOC_BYTES,
    allowed_roots,
    extract_file_refs,
    guest_brain_root,
    is_auto_attachable_ref,
    is_safe_path,
    is_valid_session_id,
    send_bytes_to_telegram,
    send_file_to_telegram,
    send_photo_batch,
    send_photo_bytes_batch,
)
from agy_tg.config import Settings
from agy_tg.host_types import HostTransport, session_allowed_roots
from agy_tg.i18n import t
from agy_tg.image_norm import is_supported_image, normalize_for_vision
from agy_tg.render import download_telegram_file_bytes, send_topic_message
from agy_tg.store import SessionRecord
from agy_tg.tg_kit.client import TelegramClient

log = structlog.get_logger(__name__)

_STEP_ICON: dict[str, str] = {
    "done": "✅",
    "in_progress": "🔄",
    "failed": "❌",
    "skipped": "⏭",
    "pending": "⬜",
}


def extract_tool_args(upd: dict[str, Any]) -> dict[str, Any]:
    """Return structured tool arguments from ACP tool_call/tool_call_update payload."""
    for key in ("args", "rawInput"):
        val = upd.get(key)
        if isinstance(val, dict):
            return val
    return {}


def parse_steps_checklist(args: dict[str, Any]) -> list[str]:
    """Format `update_steps` arguments into human-readable checklist lines."""
    raw = args.get("steps")
    if isinstance(raw, str):
        with contextlib.suppress(json.JSONDecodeError):
            raw = json.loads(raw)
    if not isinstance(raw, list):
        return []
    lines: list[str] = []
    for item in raw:
        if isinstance(item, dict) and item.get("title"):
            icon = _STEP_ICON.get(str(item.get("status", "pending")), "⬜")
            lines.append(f"{icon} {item['title']}")
    return lines


def parse_artifact_meta(args: dict[str, Any]) -> tuple[Path, bool, bool, str] | None:
    """Extract (path, user_facing, request_feedback, summary) from write_file args."""
    raw_path = args.get("Path") or args.get("path")
    meta = args.get("ArtifactMetadata")
    if isinstance(meta, str):
        with contextlib.suppress(json.JSONDecodeError):
            meta = json.loads(meta)
    if not raw_path or not isinstance(meta, dict):
        return None
    user_facing = bool(meta.get("UserFacing", meta.get("userFacing", True)))
    request_feedback = bool(meta.get("RequestFeedback", meta.get("requestFeedback", False)))
    summary = str(meta.get("Summary") or meta.get("summary") or "").strip()
    return (Path(str(raw_path)), user_facing, request_feedback, summary)


@dataclass(frozen=True, slots=True)
class InboundUpload:
    """Result of downloading and optionally normalizing an inbound Telegram upload."""

    kind: Literal["image", "file"]
    saved_path: Path
    mime: str
    image_bytes: bytes | None = None


async def save_uploaded_bytes(
    dest_dir: Path,
    raw_name: str,
    raw: bytes,
    *,
    upload_fn: Callable[[str, bytes], Awaitable[str]] | None = None,
) -> Path:
    """Persist raw uploaded bytes locally or on a remote host via upload_fn."""
    base_name = Path(raw_name or "upload.bin").name
    safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", base_name) or "upload.bin"
    if upload_fn is not None:
        return Path(await upload_fn(safe_name, raw))
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / safe_name
    if target.exists():
        stem = target.stem
        suffix = target.suffix
        counter = 1
        while (candidate := dest_dir / f"{stem}_{counter}{suffix}").exists():
            counter += 1
        target = candidate
    await asyncio.to_thread(target.write_bytes, raw)
    return target


async def download_incoming_document(
    client: TelegramClient,
    settings: Settings,
    doc: dict[str, Any],
    dest_dir: Path,
    *,
    upload_fn: Callable[[str, bytes], Awaitable[str]] | None = None,
    locale: str = "en",
) -> InboundUpload:
    """Download an incoming Telegram document, preserving the original on disk.

    Supported images (JPEG, PNG, WebP, HEIC/HEIF, BMP, TIFF) are also EXIF-rotated
    and downscaled for inline Vision blocks while keeping the untouched original on disk.
    """
    file_id = str(doc.get("file_id", ""))
    file_size = int(doc.get("file_size", 0) or 0)
    if not file_id or file_size > MAX_DOC_BYTES:
        raise ValueError(t("turn.file_too_large", locale=locale))
    try:
        raw = await download_telegram_file_bytes(
            client,
            settings.bot_token.get_secret_value(),
            file_id,
            proxy=settings.proxy,
            max_bytes=MAX_DOC_BYTES,
        )
    except ValueError:
        raise ValueError(t("turn.file_too_large", locale=locale)) from None
    mime = str(doc.get("mime_type") or "application/octet-stream").lower()
    raw_name = str(doc.get("file_name") or "upload.bin")
    saved_path = await save_uploaded_bytes(dest_dir, raw_name, raw, upload_fn=upload_fn)
    if is_supported_image(mime, raw_name):
        try:
            norm_bytes, norm_mime = await asyncio.to_thread(
                normalize_for_vision, raw, mime=mime, from_telegram_photo=False
            )
            return InboundUpload(
                kind="image", saved_path=saved_path, mime=norm_mime, image_bytes=norm_bytes
            )
        except ValueError:
            log.warning("inbound_image_normalize_fallback_file", filename=raw_name, mime=mime)
    return InboundUpload(kind="file", saved_path=saved_path, mime=mime)


async def _deliver_via_transport(
    *,
    tg: TelegramClient,
    transport: HostTransport,
    chat_id: int,
    thread_id: int,
    rec: SessionRecord,
    final_text: str,
    created_artifacts: dict[Path, tuple[bool, bool, str]],
    on_register_originals: Callable[[list[Path]], str] | None,
    locale: str = "en",
) -> tuple[int, int, int]:
    brain_dir = (
        f"{transport.brain_root.rstrip('/')}/{rec.session_id}"
        if is_valid_session_id(rec.session_id)
        else None
    )
    explicit_created = {
        str(art_path)
        for art_path, (user_facing, _rf, _sum) in created_artifacts.items()
        if user_facing
    }
    candidates: list[str] = []
    seen_raw: set[str] = set()
    for ref in extract_file_refs(final_text):
        sref = str(ref)
        if sref not in explicit_created and not is_auto_attachable_ref(
            sref, brain_session_dir=brain_dir, mode=rec.mode
        ):
            continue
        if sref not in seen_raw:
            seen_raw.add(sref)
            candidates.append(sref)
    for art_path, (user_facing, _rf, _sum) in created_artifacts.items():
        if user_facing and str(art_path) not in seen_raw:
            seen_raw.add(str(art_path))
            candidates.append(str(art_path))
    if not candidates:
        return (0, 0, 0)

    roots = session_allowed_roots(transport, rec)
    try:
        safe_files = await transport.filter_safe_files(candidates, roots)
    except Exception:
        log.warning("remote_attachment_scan_failed", host_id=transport.host_id)
        return (0, 0, 0)
    safe_files = [
        sf
        for sf in safe_files
        if sf.path in explicit_created
        or is_auto_attachable_ref(sf.path, brain_session_dir=brain_dir, mode=rec.mode)
    ]
    if not safe_files:
        return (0, 0, 0)

    images = [sf for sf in safe_files if Path(sf.name).suffix.lower() in IMAGE_EXTS]
    others = [sf for sf in safe_files if Path(sf.name).suffix.lower() not in IMAGE_EXTS]
    try:
        brain_artifacts = await transport.list_artifacts(rec.session_id)
    except Exception:
        brain_artifacts = []
    art_index = {str(item.path): (idx, item) for idx, item in enumerate(brain_artifacts)}

    sent_imgs = 0
    if images:
        loaded_imgs: list[tuple[str, bytes]] = []
        valid_paths: list[Path] = []
        for sf in images[:10]:
            try:
                raw_img = await transport.read_file(
                    sf.path, allowed_roots=roots, max_bytes=MAX_DOC_BYTES
                )
            except Exception:
                log.warning("remote_image_read_skipped", host_id=transport.host_id, path=sf.name)
                continue
            if raw_img:
                loaded_imgs.append((sf.name, raw_img))
                valid_paths.append(Path(sf.path))
        if loaded_imgs:
            orig_cb = (
                on_register_originals(valid_paths) if on_register_originals is not None else None
            )
            sent_imgs = await send_photo_bytes_batch(
                tg, chat_id, loaded_imgs, thread_id=thread_id, originals_cb=orig_cb, locale=locale
            )

    norm_created = {str(p): val for p, val in created_artifacts.items()}
    sent_docs = 0
    sent_arts = 0
    for sf in others:
        art_entry = art_index.get(sf.path)
        meta_tuple = norm_created.get(sf.path)
        is_md_artifact = sf.name.lower().endswith(".md") and (
            art_entry is not None or meta_tuple is not None
        )
        if is_md_artifact:
            idx, info = (
                art_entry
                if art_entry is not None
                else (
                    0,
                    ArtifactInfo(
                        path=Path(sf.path),
                        name=sf.name,
                        size=sf.size,
                        summary=meta_tuple[2] if meta_tuple else "",
                        user_facing=True,
                        request_feedback=meta_tuple[1] if meta_tuple else False,
                    ),
                )
            )
            if meta_tuple is not None and meta_tuple[1] and not info.request_feedback:
                info = ArtifactInfo(
                    path=info.path,
                    name=info.name,
                    size=info.size,
                    summary=info.summary or meta_tuple[2],
                    user_facing=True,
                    request_feedback=True,
                    updated_ts=info.updated_ts,
                )
            card_html, kb = render_artifact_card(info, idx, locale=locale)
            await send_topic_message(tg, chat_id, card_html, thread_id=thread_id, reply_markup=kb)
            sent_arts += 1
        else:
            try:
                raw_doc = await transport.read_file(
                    sf.path, allowed_roots=roots, max_bytes=MAX_DOC_BYTES
                )
            except Exception:
                log.warning("remote_doc_read_skipped", host_id=transport.host_id, path=sf.name)
                continue
            mid = await send_bytes_to_telegram(
                tg, chat_id, sf.name, raw_doc, thread_id=thread_id, as_photo=False, caption=sf.name
            )
            if mid is not None:
                sent_docs += 1
    return (sent_imgs, sent_docs, sent_arts)


async def deliver_turn_files(
    *,
    tg: TelegramClient,
    settings: Settings,
    chat_id: int,
    thread_id: int,
    rec: SessionRecord,
    final_text: str,
    created_artifacts: dict[Path, tuple[bool, bool, str]],
    on_register_originals: Callable[[list[Path]], str] | None,
    transport: HostTransport | None = None,
    is_guest: bool = False,
    locale: str = "en",
) -> tuple[int, int, int]:
    """Send referenced images, documents, and UserFacing Markdown artifacts safely."""
    if transport is not None and not is_guest and not transport.is_local:
        return await _deliver_via_transport(
            tg=tg,
            transport=transport,
            chat_id=chat_id,
            thread_id=thread_id,
            rec=rec,
            final_text=final_text,
            created_artifacts=created_artifacts,
            on_register_originals=on_register_originals,
            locale=locale,
        )
    roots = allowed_roots(settings, rec, is_guest=is_guest)
    b_root = guest_brain_root(settings) if is_guest else settings.brain_root
    brain_dir = (
        (b_root / rec.session_id).resolve(strict=False)
        if is_valid_session_id(rec.session_id)
        else None
    )
    norm_created = {p.resolve(strict=False): val for p, val in created_artifacts.items()}
    explicit_created = {p for p, (uf, _rf, _sum) in norm_created.items() if uf}
    ordered_paths: list[Path] = []
    seen: set[Path] = set()

    def _add(cand: Path, *, explicit: bool = False) -> None:
        if not explicit and not is_auto_attachable_ref(
            cand, brain_session_dir=brain_dir, mode=rec.mode
        ):
            return
        safe = is_safe_path(cand, roots)
        if safe is None:
            log.warning("attachment_blocked_or_missing", candidate=str(cand))
            return
        if not explicit and not is_auto_attachable_ref(
            safe, brain_session_dir=brain_dir, mode=rec.mode
        ):
            return
        if safe not in seen:
            seen.add(safe)
            ordered_paths.append(safe)

    for ref in extract_file_refs(final_text):
        _add(ref, explicit=ref.resolve(strict=False) in explicit_created)
    for art_path, (user_facing, _rf, _sum) in created_artifacts.items():
        if user_facing:
            _add(art_path, explicit=True)
    if not ordered_paths:
        return (0, 0, 0)

    images = [p for p in ordered_paths if p.suffix.lower() in IMAGE_EXTS]
    others = [p for p in ordered_paths if p.suffix.lower() not in IMAGE_EXTS]
    brain_artifacts = discover_artifacts(b_root, rec.session_id)
    art_index = {item.path.resolve(): (idx, item) for idx, item in enumerate(brain_artifacts)}

    sent_imgs = 0
    if images:
        orig_cb = on_register_originals(images) if on_register_originals is not None else None
        sent_imgs = await send_photo_batch(
            tg, chat_id, images, thread_id=thread_id, originals_cb=orig_cb, locale=locale
        )

    sent_docs = 0
    sent_arts = 0
    for path in others:
        art_entry = art_index.get(path)
        meta_tuple = norm_created.get(path.resolve(strict=False))
        is_md_artifact = path.suffix.lower() == ".md" and (
            art_entry is not None or meta_tuple is not None
        )
        if is_md_artifact:
            idx, info = (
                art_entry
                if art_entry is not None
                else (
                    0,
                    ArtifactInfo(
                        path=path,
                        name=path.name,
                        size=path.stat().st_size,
                        summary=meta_tuple[2] if meta_tuple else "",
                        user_facing=True,
                        request_feedback=meta_tuple[1] if meta_tuple else False,
                    ),
                )
            )
            if meta_tuple is not None and meta_tuple[1] and not info.request_feedback:
                info = ArtifactInfo(
                    path=info.path,
                    name=info.name,
                    size=info.size,
                    summary=info.summary or meta_tuple[2],
                    user_facing=True,
                    request_feedback=True,
                    updated_ts=info.updated_ts,
                )
            card_html, kb = render_artifact_card(info, idx, locale=locale)
            await send_topic_message(tg, chat_id, card_html, thread_id=thread_id, reply_markup=kb)
            sent_arts += 1
        else:
            mid = await send_file_to_telegram(
                tg, chat_id, path, thread_id=thread_id, as_photo=False, caption=path.name
            )
            if mid is not None:
                sent_docs += 1
    return (sent_imgs, sent_docs, sent_arts)
