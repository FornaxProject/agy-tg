"""Allowlist and role access control helpers for Telegram updates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Actor:
    """Identity extracted from an incoming Telegram update."""

    user_id: int
    chat_id: int | None = None
    username: str | None = None


@dataclass(frozen=True, slots=True)
class AccessPolicy:
    """Immutable allowlist / admin gate for Telegram bot handlers."""

    allowed_user_ids: frozenset[int]
    admin_user_ids: frozenset[int] = frozenset()
    allow_all: bool = False

    def is_admin(self, user_id: int | None) -> bool:
        """Return True when user_id is an explicit admin."""
        return user_id is not None and user_id in self.admin_user_ids

    def is_allowed(self, user_id: int | None) -> bool:
        """Return True when user_id may interact with the bot."""
        if user_id is None:
            return False
        if self.allow_all:
            return True
        return user_id in self.allowed_user_ids or user_id in self.admin_user_ids

    def is_update_allowed(self, update: dict[str, Any]) -> bool:
        """Extract actor from update and verify allowlist membership."""
        actor = extract_actor(update)
        return actor is not None and self.is_allowed(actor.user_id)


def extract_actor(update: dict[str, Any]) -> Actor | None:
    """Extract (user_id, chat_id, username) from message, edited_message, or callback_query."""
    callback = update.get("callback_query")
    if isinstance(callback, dict):
        return _actor_from_parts(callback.get("from"), callback.get("message"))

    for key in ("message", "edited_message", "channel_post"):
        msg = update.get(key)
        if isinstance(msg, dict):
            return _actor_from_parts(msg.get("from"), msg)
    return None


def _actor_from_parts(sender: Any, message: Any) -> Actor | None:
    if not isinstance(sender, dict):
        return None
    user_id = sender.get("id")
    if not isinstance(user_id, int) or isinstance(user_id, bool):
        return None

    chat_id: int | None = None
    if isinstance(message, dict):
        chat = message.get("chat")
        if isinstance(chat, dict):
            raw_chat_id = chat.get("id")
            if isinstance(raw_chat_id, int) and not isinstance(raw_chat_id, bool):
                chat_id = raw_chat_id

    raw_username = sender.get("username")
    username = raw_username if isinstance(raw_username, str) and raw_username else None
    return Actor(user_id=user_id, chat_id=chat_id, username=username)
