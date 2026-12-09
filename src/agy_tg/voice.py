"""Local speech-to-text transcription for Telegram voice/audio messages via faster-whisper."""

from __future__ import annotations

import asyncio
import gc
import importlib
import importlib.util
import tempfile
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import structlog

from agy_tg.auth import scrub_sensitive_text
from agy_tg.i18n import t
from agy_tg.render import (
    delete_message_safe,
    download_telegram_file_bytes,
    send_topic_message,
)
from agy_tg.tg_kit.markup import escape_html

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

log = structlog.get_logger(__name__)


class _SegmentLike(Protocol):
    text: str


class _WhisperModelLike(Protocol):
    def transcribe(
        self, audio: str, *, language: str | None = None, vad_filter: bool = True
    ) -> tuple[Iterable[_SegmentLike], Any]: ...


def _default_model_factory(model_name: str) -> _WhisperModelLike:
    mod = importlib.import_module("faster_whisper")
    cls: Any = mod.WhisperModel
    model: _WhisperModelLike = cls(model_name, device="cpu", compute_type="int8")
    return model


class VoiceTranscriber:
    """Lazy-loading local faster-whisper transcriber with idle RAM unloading."""

    def __init__(
        self,
        *,
        model_name: str = "small",
        language: str | None = None,
        idle_unload_sec: int = 600,
        model_factory: Callable[[str], _WhisperModelLike] | None = None,
    ) -> None:
        self._model_name = model_name
        self._language = language
        self._idle_unload_sec = idle_unload_sec
        self._model_factory = model_factory
        self._model: _WhisperModelLike | None = None
        self._last_used = 0.0
        self._lock = asyncio.Lock()

    def is_available(self) -> bool:
        """Return True if a transcriber backend (custom or faster-whisper) is available."""
        if self._model_factory is not None:
            return True
        return importlib.util.find_spec("faster_whisper") is not None

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    def _transcribe_sync(self, audio_path: Path) -> str:
        if self._model is None:
            factory = self._model_factory or _default_model_factory
            log.info("voice_model_loading", model=self._model_name)
            self._model = factory(self._model_name)
            self._last_used = time.monotonic()
        segments, _info = self._model.transcribe(
            str(audio_path), language=self._language, vad_filter=True
        )
        parts = [seg.text.strip() for seg in segments if seg.text.strip()]
        return " ".join(parts).strip()

    async def transcribe_file(self, audio_path: Path) -> str:
        """Transcribe an audio file off the asyncio event loop."""
        async with self._lock:
            text = await asyncio.to_thread(self._transcribe_sync, audio_path)
            self._last_used = time.monotonic()
            return text

    def maybe_unload_idle(self, *, now: float | None = None) -> bool:
        """Release the Whisper model from RAM after idle_unload_sec of inactivity."""
        if self._model is None or self._idle_unload_sec <= 0 or self._lock.locked():
            return False
        current = time.monotonic() if now is None else now
        if current - self._last_used < self._idle_unload_sec:
            return False
        self._model = None
        gc.collect()
        log.info("voice_model_unloaded_idle", model=self._model_name)
        return True


def extract_voice_payload(msg: dict[str, Any]) -> tuple[str, int, str] | None:
    """Return (file_id, file_size, suffix) from Telegram voice or audio payload."""
    raw = msg.get("voice")
    default_ext = ".ogg"
    if not isinstance(raw, dict):
        raw = msg.get("audio")
        default_ext = ".mp3"
    if not isinstance(raw, dict):
        return None
    file_id = raw.get("file_id")
    if not isinstance(file_id, str) or not file_id:
        return None
    size = int(raw["file_size"]) if isinstance(raw.get("file_size"), int) else 0
    mime = str(raw.get("mime_type") or "").lower()
    if "ogg" in mime or "opus" in mime:
        ext = ".ogg"
    elif "mp4" in mime or "m4a" in mime:
        ext = ".m4a"
    elif "wav" in mime:
        ext = ".wav"
    elif "mpeg" in mime or "mp3" in mime:
        ext = ".mp3"
    else:
        ext = default_ext
    return file_id, size, ext


async def transcribe_telegram_voice(
    ctrl: BridgeController,
    msg: dict[str, Any],
    chat_id: int,
    thread_id: int,
    *,
    user_id: int | None = None,
) -> str | None:
    """Download and transcribe a Telegram voice/audio message, returning transcript text."""
    payload = extract_voice_payload(msg)
    if payload is None:
        return None
    file_id, size, ext = payload
    loc = ctrl.locale_for(user_id)
    if not ctrl.cfg.voice_enabled:
        await send_topic_message(
            ctrl.tg, chat_id, t("voice.disabled", locale=loc), thread_id=thread_id
        )
        return None
    is_guest = ctrl.is_guest_user(user_id)
    if not ctrl.voice.is_available():
        key = "voice.unavailable_guest" if is_guest else "voice.unavailable"
        await send_topic_message(ctrl.tg, chat_id, t(key, locale=loc), thread_id=thread_id)
        return None
    if size > ctrl.cfg.voice_max_bytes:
        limit_mb = ctrl.cfg.voice_max_bytes // (1024 * 1024)
        await send_topic_message(
            ctrl.tg,
            chat_id,
            t("voice.too_large", locale=loc, limit_mb=limit_mb),
            thread_id=thread_id,
        )
        return None

    status_mid = await send_topic_message(
        ctrl.tg, chat_id, t("voice.recognizing", locale=loc), thread_id=thread_id
    )
    tmp_path: Path | None = None
    try:
        raw_bytes = await download_telegram_file_bytes(
            ctrl.tg,
            ctrl.cfg.bot_token.get_secret_value(),
            file_id,
            proxy=ctrl.cfg.proxy,
            max_bytes=ctrl.cfg.voice_max_bytes,
        )
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
            tmp.write(raw_bytes)
            tmp_path = Path(tmp.name)
        transcript = await ctrl.voice.transcribe_file(tmp_path)
    except Exception as exc:
        log.warning(
            "voice_transcription_failed", chat_id=chat_id, err=scrub_sensitive_text(str(exc))
        )
        if status_mid is not None:
            await delete_message_safe(ctrl.tg, chat_id, status_mid)
        if is_guest:
            err_html = t("voice.failed_guest", locale=loc)
        else:
            safe_err = scrub_sensitive_text(str(exc))[:200]
            err_html = f"{t('voice.failed', locale=loc)}\n<code>{escape_html(safe_err)}</code>"
        await send_topic_message(ctrl.tg, chat_id, err_html, thread_id=thread_id)
        return None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)

    if status_mid is not None:
        await delete_message_safe(ctrl.tg, chat_id, status_mid)
    if not transcript:
        await send_topic_message(
            ctrl.tg, chat_id, t("voice.empty", locale=loc), thread_id=thread_id
        )
        return None
    preview = transcript if len(transcript) <= 500 else f"{transcript[:497]}…"
    await send_topic_message(
        ctrl.tg,
        chat_id,
        f"{t('voice.recognized', locale=loc)}\n<i>{escape_html(preview)}</i>",
        thread_id=thread_id,
    )
    return transcript
