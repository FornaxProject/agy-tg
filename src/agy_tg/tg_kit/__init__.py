"""Lightweight async Telegram Bot API toolkit embedded in agy-tg."""

from agy_tg.tg_kit.access import AccessPolicy, Actor, extract_actor
from agy_tg.tg_kit.client import TelegramApiError, TelegramClient
from agy_tg.tg_kit.logging import redact_bot_tokens, scrub_tokens
from agy_tg.tg_kit.markup import (
    TELEGRAM_MAX_CALLBACK_BYTES,
    TELEGRAM_MAX_MESSAGE_LEN,
    TELEGRAM_MAX_PLACEHOLDER_LEN,
    ButtonStyle,
    CallbackCodec,
    InlineKeyboardBuilder,
    ReplyKeyboardBuilder,
    chunk_text,
    escape_html,
)
from agy_tg.tg_kit.polling import PollingConfig, run_polling
from agy_tg.tg_kit.profile import (
    BotCommandSpec,
    BotProfile,
    ProfileReport,
    apply_bot_profile,
    load_bot_profile,
)

__all__ = [
    "TELEGRAM_MAX_CALLBACK_BYTES",
    "TELEGRAM_MAX_MESSAGE_LEN",
    "TELEGRAM_MAX_PLACEHOLDER_LEN",
    "AccessPolicy",
    "Actor",
    "BotCommandSpec",
    "BotProfile",
    "ButtonStyle",
    "CallbackCodec",
    "InlineKeyboardBuilder",
    "PollingConfig",
    "ProfileReport",
    "ReplyKeyboardBuilder",
    "TelegramApiError",
    "TelegramClient",
    "apply_bot_profile",
    "chunk_text",
    "escape_html",
    "extract_actor",
    "load_bot_profile",
    "redact_bot_tokens",
    "run_polling",
    "scrub_tokens",
]
