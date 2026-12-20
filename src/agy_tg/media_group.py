"""Debounce buffer merging Telegram media_group_id albums into a single ACP turn."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import structlog

from agy_tg.auth import ActorInfo

log = structlog.get_logger(__name__)

_MAX_ALBUM_ITEMS = 10

AlbumFlushCallback = Callable[
    [
        ActorInfo,
        str,
        list[Any],
        dict[str, Any] | None,
        list[dict[str, Any]],
        list[dict[str, Any]],
    ],
    Awaitable[None],
]


@dataclass(slots=True)
class _AlbumBucket:
    actor: ActorInfo
    captions: list[str] = field(default_factory=list)
    photos: list[dict[str, Any]] = field(default_factory=list)
    documents: list[dict[str, Any]] = field(default_factory=list)
    timer: asyncio.Task[None] | None = None


class MediaGroupBuffer:
    """Coalesce Telegram album messages sharing `media_group_id` before dispatching."""

    def __init__(self, on_flush: AlbumFlushCallback, *, debounce_sec: float = 0.7) -> None:
        self._on_flush = on_flush
        self._debounce_sec = max(0.05, debounce_sec)
        self._buckets: dict[tuple[int, int, str], _AlbumBucket] = {}

    def add(
        self,
        *,
        actor: ActorInfo,
        media_group_id: str,
        text: str,
        photos: list[Any],
        document: dict[str, Any] | None,
    ) -> None:
        """Append one album item and reset the flush debounce timer."""
        key = (actor.chat_id, actor.thread_id, media_group_id)
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = _AlbumBucket(actor=actor)
            self._buckets[key] = bucket
        if text:
            bucket.captions.append(text)
        if photos and len(bucket.photos) < _MAX_ALBUM_ITEMS:
            best = photos[-1]
            if isinstance(best, dict) and isinstance(best.get("file_id"), str):
                bucket.photos.append(best)
        if document is not None and len(bucket.documents) < _MAX_ALBUM_ITEMS:
            bucket.documents.append(document)

        if bucket.timer is not None and not bucket.timer.done():
            bucket.timer.cancel()
        bucket.timer = asyncio.create_task(self._flush_after(key))

    async def _flush_after(self, key: tuple[int, int, str]) -> None:
        try:
            await asyncio.sleep(self._debounce_sec)
        except asyncio.CancelledError:
            return
        bucket = self._buckets.pop(key, None)
        if bucket is None:
            return
        merged_text = "\n\n".join(bucket.captions).strip()
        first_photo: list[Any] = [bucket.photos[0]] if bucket.photos else []
        extra_photos = bucket.photos[1:]
        first_doc = bucket.documents[0] if bucket.documents else None
        extra_docs = bucket.documents[1:]
        try:
            await self._on_flush(
                bucket.actor,
                merged_text,
                first_photo,
                first_doc,
                extra_photos,
                extra_docs,
            )
        except Exception:
            log.exception(
                "media_group_flush_failed",
                chat_id=bucket.actor.chat_id,
                thread_id=bucket.actor.thread_id,
            )

    async def close(self) -> None:
        """Cancel all pending album timers cleanly on shutdown."""
        timers = [
            b.timer for b in self._buckets.values() if b.timer is not None and not b.timer.done()
        ]
        self._buckets.clear()
        for timer in timers:
            timer.cancel()
        if timers:
            with contextlib.suppress(Exception):
                await asyncio.gather(*timers, return_exceptions=True)
