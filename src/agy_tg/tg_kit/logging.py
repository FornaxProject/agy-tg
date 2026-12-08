"""Structlog processor and helpers for redacting Telegram bot tokens."""

from __future__ import annotations

import re
from collections.abc import MutableMapping
from typing import Any

_BOT_TOKEN_RE = re.compile(r"(?:bot)?\d{6,14}:[A-Za-z0-9_-]{20,}")
_REDACTED = "bot<REDACTED>"


def scrub_tokens(value: str) -> str:
    """Replace Telegram bot token substrings with a safe redaction marker."""
    return _BOT_TOKEN_RE.sub(_REDACTED, value)


def _scrub_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return scrub_tokens(obj)
    if isinstance(obj, dict):
        return {k: _scrub_obj(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub_obj(item) for item in obj]
    if isinstance(obj, tuple):
        return tuple(_scrub_obj(item) for item in obj)
    return obj


def redact_bot_tokens(
    _logger: Any,
    _method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    """Structlog processor that redacts bot tokens from all string values in event_dict."""
    for key in list(event_dict.keys()):
        event_dict[key] = _scrub_obj(event_dict[key])
    return event_dict
