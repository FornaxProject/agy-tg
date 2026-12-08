"""Telegram HTML escaping, message chunking, inline keyboards, and callback codecs."""

from __future__ import annotations

import html
from typing import Any, Literal

TELEGRAM_MAX_MESSAGE_LEN = 4096
TELEGRAM_MAX_CALLBACK_BYTES = 64
TELEGRAM_MAX_PLACEHOLDER_LEN = 64

ButtonStyle = Literal["primary", "success", "danger"]
_VALID_BUTTON_STYLES: frozenset[str] = frozenset({"primary", "success", "danger"})


def _validate_style(style: ButtonStyle | None) -> ButtonStyle | None:
    if style is not None and style not in _VALID_BUTTON_STYLES:
        allowed = sorted(_VALID_BUTTON_STYLES)
        raise ValueError(f"button style must be one of {allowed}, got {style!r}")
    return style


def escape_html(text: str) -> str:
    """Escape text safely for Telegram parse_mode=HTML."""
    return html.escape(text, quote=True)


def chunk_text(text: str, *, max_len: int = TELEGRAM_MAX_MESSAGE_LEN) -> list[str]:
    """Split long messages into chunks <= max_len, preferring paragraph or line boundaries."""
    if max_len <= 0:
        raise ValueError("max_len must be positive")
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    remaining = text
    while len(remaining) > max_len:
        if remaining[max_len] in ("\n", " "):
            cut = max_len
        else:
            window = remaining[:max_len]
            cut = window.rfind("\n\n")
            if cut <= 0:
                cut = window.rfind("\n")
            if cut <= 0:
                cut = window.rfind(" ")
            if cut <= 0:
                cut = max_len
        chunk = remaining[:cut].rstrip()
        if not chunk:
            chunk = remaining[:max_len]
            cut = max_len
        chunks.append(chunk)
        remaining = remaining[cut:].lstrip("\n ")
    if remaining:
        chunks.append(remaining)
    return chunks


class InlineKeyboardBuilder:
    """Fluent builder producing Telegram InlineKeyboardMarkup dicts."""

    def __init__(self) -> None:
        self._rows: list[list[dict[str, str]]] = []

    def row(self, *buttons: dict[str, str]) -> InlineKeyboardBuilder:
        """Append a row of inline buttons."""
        if buttons:
            self._rows.append(list(buttons))
        return self

    @staticmethod
    def callback_button(
        text: str,
        callback_data: str,
        *,
        style: ButtonStyle | None = None,
    ) -> dict[str, str]:
        """Build a callback button, validating Telegram's 64-byte UTF-8 limit and optional style."""
        encoded = callback_data.encode("utf-8")
        if not encoded or len(encoded) > TELEGRAM_MAX_CALLBACK_BYTES:
            raise ValueError(
                f"callback_data must be 1..{TELEGRAM_MAX_CALLBACK_BYTES} UTF-8 bytes, "
                f"got {len(encoded)}"
            )
        btn: dict[str, str] = {"text": text, "callback_data": callback_data}
        validated = _validate_style(style)
        if validated is not None:
            btn["style"] = validated
        return btn

    @staticmethod
    def url_button(text: str, url: str) -> dict[str, str]:
        """Build a URL button."""
        if not url.startswith(("https://", "http://", "tg://")):
            raise ValueError("URL button must use https://, http://, or tg:// scheme")
        return {"text": text, "url": url}

    def build(self) -> dict[str, Any]:
        """Return Telegram InlineKeyboardMarkup JSON payload."""
        return {"inline_keyboard": [list(r) for r in self._rows]}


class ReplyKeyboardBuilder:
    """Fluent builder producing Telegram ReplyKeyboardMarkup dicts (bot-identity §5 defaults)."""

    def __init__(
        self,
        *,
        resize_keyboard: bool = True,
        is_persistent: bool = True,
        one_time_keyboard: bool = False,
        input_field_placeholder: str | None = None,
        selective: bool = False,
    ) -> None:
        if input_field_placeholder and len(input_field_placeholder) > TELEGRAM_MAX_PLACEHOLDER_LEN:
            raise ValueError(
                f"input_field_placeholder must be <= {TELEGRAM_MAX_PLACEHOLDER_LEN} chars, "
                f"got {len(input_field_placeholder)}"
            )
        self._resize_keyboard = resize_keyboard
        self._is_persistent = is_persistent
        self._one_time_keyboard = one_time_keyboard
        self._placeholder = input_field_placeholder
        self._selective = selective
        self._rows: list[list[dict[str, str]]] = []

    @staticmethod
    def button(text: str, *, style: ButtonStyle | None = None) -> dict[str, str]:
        """Build a KeyboardButton dict with optional Telegram Bot API visual style."""
        if not text:
            raise ValueError("reply button text must be non-empty")
        btn: dict[str, str] = {"text": text}
        validated = _validate_style(style)
        if validated is not None:
            btn["style"] = validated
        return btn

    def row(self, *buttons: str | dict[str, str]) -> ReplyKeyboardBuilder:
        """Append a row of reply buttons (accepts plain labels or button dicts)."""
        if buttons:
            self._rows.append([self.button(b) if isinstance(b, str) else dict(b) for b in buttons])
        return self

    def build(self) -> dict[str, Any]:
        """Return Telegram ReplyKeyboardMarkup JSON payload."""
        payload: dict[str, Any] = {
            "keyboard": [list(r) for r in self._rows],
            "resize_keyboard": self._resize_keyboard,
            "is_persistent": self._is_persistent,
        }
        if self._one_time_keyboard:
            payload["one_time_keyboard"] = True
        if self._placeholder is not None:
            payload["input_field_placeholder"] = self._placeholder
        if self._selective:
            payload["selective"] = True
        return payload

    @staticmethod
    def remove(*, selective: bool = False) -> dict[str, Any]:
        """Return Telegram ReplyKeyboardRemove JSON payload."""
        payload: dict[str, Any] = {"remove_keyboard": True}
        if selective:
            payload["selective"] = True
        return payload


class CallbackCodec:
    """Encode and decode compact delimiter-separated callback payloads (<= 64 UTF-8 bytes)."""

    def __init__(self, prefix: str, *, sep: str = ":") -> None:
        if not prefix or sep in prefix:
            raise ValueError("prefix must be non-empty and must not contain separator")
        self._prefix = prefix
        self._sep = sep

    def encode(self, *parts: str | int) -> str:
        """Pack prefix and parts into a validated callback_data string."""
        tokens = [self._prefix]
        for part in parts:
            text = str(part)
            if self._sep in text:
                raise ValueError(f"callback part {text!r} must not contain {self._sep!r}")
            tokens.append(text)
        payload = self._sep.join(tokens)
        raw_len = len(payload.encode("utf-8"))
        if raw_len > TELEGRAM_MAX_CALLBACK_BYTES:
            raise ValueError(
                f"encoded callback exceeds {TELEGRAM_MAX_CALLBACK_BYTES} bytes ({raw_len})"
            )
        return payload

    def decode(self, data: str) -> tuple[str, ...] | None:
        """Unpack callback_data if it matches this codec's prefix, otherwise return None."""
        tokens = data.split(self._sep)
        if not tokens or tokens[0] != self._prefix:
            return None
        return tuple(tokens[1:])
