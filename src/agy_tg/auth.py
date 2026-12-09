"""Fail-closed RBAC, first-run owner claim, one-time invites, knock flow, and log redaction."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from collections.abc import MutableMapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from agy_tg.config import Settings
from agy_tg.store import SessionStore
from agy_tg.tg_kit.logging import scrub_tokens
from agy_tg.user_store import UserRecord, UserStore

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"claim_[A-Za-z0-9_-]{8,}"), "claim_<REDACTED>"),
    (re.compile(r"inv_[A-Za-z0-9_-]{8,}"), "inv_<REDACTED>"),
    (re.compile(r"\b(code|access_token|refresh_token)=[^&\s\"']+"), r"\1=<REDACTED>"),
    (re.compile(r"4/0[A-Za-z0-9_-]{12,}"), "4/0<REDACTED>"),
    (re.compile(r"4%2[Ff]0[A-Za-z0-9_%-]{12,}"), "4%2F0<REDACTED>"),
)


def scrub_sensitive_text(value: str) -> str:
    """Redact bot tokens, invite/claim secrets, and Google OAuth codes from text."""
    out = scrub_tokens(value)
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        return scrub_sensitive_text(value)
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_scrub(v) for v in value)
    return value


def redact_sensitive_tokens(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Structlog processor redacting invite/claim tokens and OAuth codes."""
    for key in list(event_dict.keys()):
        event_dict[key] = _scrub(event_dict[key])
    return event_dict


def hash_token(raw: str) -> str:
    """Return hex SHA-256 digest of a high-entropy token."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ActorInfo:
    """Normalized sender and chat metadata extracted from a Telegram update."""

    user_id: int
    username: str
    display_name: str
    chat_id: int
    chat_type: str
    thread_id: int


def extract_actor(update: dict[str, Any]) -> ActorInfo | None:
    """Extract sender and chat details from a Telegram message or callback_query update."""
    cb = update.get("callback_query")
    if isinstance(cb, dict):
        sender = cb.get("from")
        raw_msg = cb.get("message")
        msg = raw_msg if isinstance(raw_msg, dict) else {}
    elif isinstance(raw_msg := update.get("message"), dict):
        msg, sender = raw_msg, raw_msg.get("from")
    else:
        return None
    if not isinstance(sender, dict) or not isinstance(sender.get("id"), int):
        return None
    chat = raw_c if isinstance(raw_c := msg.get("chat"), dict) else {}
    user_id = int(sender["id"])
    chat_id = int(chat["id"]) if isinstance(chat.get("id"), int) else user_id
    chat_type = str(chat.get("type") or ("private" if chat_id == user_id else "supergroup"))
    thread_id = int(tid) if isinstance(tid := msg.get("message_thread_id"), int) else 0
    username = str(sender.get("username") or "").strip()
    parts = [str(sender.get(k) or "").strip() for k in ("first_name", "last_name")]
    display = " ".join(p for p in parts if p) or (f"@{username}" if username else str(user_id))
    return ActorInfo(user_id, username, display, chat_id, chat_type, thread_id)


class AuthManager:
    """Fail-closed RBAC manager with first-run claim, single-use invites, and knock flow."""

    def __init__(
        self,
        *,
        settings: Settings,
        store: SessionStore,
        user_store: UserStore,
        bot_username: str = "",
    ) -> None:
        self.cfg = settings
        self.store = store
        self.user_store = user_store
        self.bot_username = bot_username.lstrip("@")
        self._claim_hash: str | None = None
        self._claim_expires: datetime | None = None
        self.claim_code: str | None = self._bootstrap()

    def _bootstrap(self) -> str | None:
        if self.cfg.owner_id is not None:
            self.user_store.upsert_user(
                user_id=self.cfg.owner_id,
                role="owner",
                assigned_model=self.cfg.default_model,
                assigned_effort=self.cfg.default_effort,
                limit_5h_pct=0.0,
                limit_weekly_pct=0.0,
            )
            self.store.backfill_owner(self.cfg.owner_id)
            return None
        if (existing_owner := self.user_store.get_owner()) is not None:
            self.store.backfill_owner(existing_owner.user_id)
            return None
        raw = secrets.token_urlsafe(24)
        self._claim_hash = hash_token(raw)
        self._claim_expires = datetime.now(UTC) + timedelta(minutes=10)
        return raw

    @property
    def owner_id(self) -> int | None:
        if self.cfg.owner_id is not None:
            return self.cfg.owner_id
        owner = self.user_store.get_owner()
        return owner.user_id if owner is not None else None

    def is_owner(self, user_id: int) -> bool:
        return (oid := self.owner_id) is not None and user_id == oid

    def get_role(self, user_id: int) -> str | None:
        if self.is_owner(user_id):
            return "owner"
        rec = self.user_store.get_user(user_id)
        if rec is None:
            return None
        if rec.role == "owner" and self.cfg.owner_id is not None:
            return None
        return rec.role

    def can_use_chat(self, actor: ActorInfo) -> bool:
        """Owners can use DM & supergroups; guests are strictly DM-only."""
        role = self.get_role(actor.user_id)
        if role == "owner":
            return True
        return role == "guest" and actor.chat_type == "private" and actor.chat_id == actor.user_id

    def effective_model_and_effort(self, user: UserRecord) -> tuple[str, str]:
        """Return admin-enforced (model, effort) for a guest user."""
        return (
            user.assigned_model or self.cfg.guest_default_model,
            user.assigned_effort or self.cfg.guest_default_effort,
        )

    def format_claim_link(self) -> str | None:
        if not self.claim_code:
            return None
        prefix = f"https://t.me/{self.bot_username}?start=" if self.bot_username else "/start "
        return f"{prefix}claim_{self.claim_code}"

    def try_claim_owner(
        self, actor: ActorInfo, raw_code: str, *, now: datetime | None = None
    ) -> bool:
        """Atomically claim ownership once when no owner is configured."""
        if self._claim_hash is None or self.owner_id is not None or self._claim_expires is None:
            return False
        if (now or datetime.now(UTC)) >= self._claim_expires:
            self._claim_hash = None
            return False
        if not hmac.compare_digest(hash_token(raw_code), self._claim_hash):
            return False
        self._claim_hash = self.claim_code = None
        self.user_store.upsert_user(
            user_id=actor.user_id,
            role="owner",
            username=actor.username,
            display_name=actor.display_name,
            assigned_model=self.cfg.default_model,
            assigned_effort=self.cfg.default_effort,
            limit_5h_pct=0.0,
            limit_weekly_pct=0.0,
        )
        self.store.backfill_owner(actor.user_id)
        return True

    def create_invite_link(self, *, ttl_hours: int = 24) -> str:
        raw = secrets.token_urlsafe(24)
        self.user_store.create_invite(hash_token(raw), role="guest", ttl_hours=ttl_hours)
        prefix = f"https://t.me/{self.bot_username}?start=" if self.bot_username else "/start "
        return f"{prefix}inv_{raw}"

    def try_redeem_invite(
        self, actor: ActorInfo, raw_token: str, *, now: datetime | None = None
    ) -> UserRecord | None:
        existing = self.user_store.get_user(actor.user_id)
        if existing is not None and existing.role in ("banned", "owner", "guest"):
            return None
        inv = self.user_store.consume_invite(hash_token(raw_token), actor.user_id, now=now)
        if inv is None:
            return None
        return self.user_store.upsert_user(
            user_id=actor.user_id,
            role=inv.role,
            username=actor.username,
            display_name=actor.display_name,
            assigned_model=self.cfg.guest_default_model,
            assigned_effort=self.cfg.guest_default_effort,
            limit_5h_pct=self.cfg.guest_default_limit_5h_pct,
            limit_weekly_pct=self.cfg.guest_default_limit_weekly_pct,
            approved_by=self.owner_id,
        )

    def register_knock(
        self, actor: ActorInfo, *, now: datetime | None = None
    ) -> tuple[bool, UserRecord | None]:
        """Record an access request from an unknown user (rate-limited to 1 per 24h)."""
        cur = now or datetime.now(UTC)
        if (existing := self.user_store.get_user(actor.user_id)) is not None:
            if existing.role in ("banned", "owner", "guest"):
                return False, existing
            if existing.last_knock_at:
                try:
                    if cur - datetime.fromisoformat(existing.last_knock_at) < timedelta(hours=24):
                        return False, existing
                except ValueError:
                    pass
        rec = self.user_store.upsert_user(
            user_id=actor.user_id,
            role="pending",
            username=actor.username,
            display_name=actor.display_name,
            assigned_model=self.cfg.guest_default_model,
            assigned_effort=self.cfg.guest_default_effort,
            limit_5h_pct=self.cfg.guest_default_limit_5h_pct,
            limit_weekly_pct=self.cfg.guest_default_limit_weekly_pct,
            last_knock_at=cur.isoformat(),
        )
        return True, rec
