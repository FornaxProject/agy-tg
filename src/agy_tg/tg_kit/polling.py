"""Resilient Telegram getUpdates long-polling loop with backoff and graceful shutdown."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import structlog

from agy_tg.tg_kit.client import TelegramApiError, TelegramClient

log = structlog.get_logger(__name__)

UpdateHandler = Callable[[dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class PollingConfig:
    """Tuning parameters for Telegram long polling."""

    poll_seconds: int = 25
    initial_backoff_seconds: float = 1.0
    max_backoff_seconds: float = 30.0
    allowed_updates: tuple[str, ...] | None = None


async def _sleep_or_stop(stop_event: asyncio.Event | None, delay: float) -> bool:
    """Sleep for delay seconds; return True if stop_event fired early."""
    if stop_event is None:
        await asyncio.sleep(delay)
        return False
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=delay)
        return True
    except TimeoutError:
        return False


async def run_polling(
    client: TelegramClient,
    handler: UpdateHandler,
    *,
    config: PollingConfig | None = None,
    stop_event: asyncio.Event | None = None,
    initial_offset: int | None = None,
    on_poll_ok: Callable[[], None] | None = None,
) -> int | None:
    """Poll Telegram updates until stop_event is set; return the last processed offset."""
    cfg = config or PollingConfig()
    allowed = list(cfg.allowed_updates) if cfg.allowed_updates is not None else None
    offset = initial_offset
    backoff = cfg.initial_backoff_seconds

    while stop_event is None or not stop_event.is_set():
        try:
            if stop_event is None:
                updates = await client.get_updates(
                    offset=offset,
                    poll_seconds=cfg.poll_seconds,
                    allowed_updates=allowed,
                )
            else:
                poll_task = asyncio.create_task(
                    client.get_updates(
                        offset=offset,
                        poll_seconds=cfg.poll_seconds,
                        allowed_updates=allowed,
                    )
                )
                stop_task = asyncio.create_task(stop_event.wait())
                done, pending = await asyncio.wait(
                    {poll_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
                )
                for p_task in pending:
                    p_task.cancel()
                for p_task in pending:
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await p_task
                if stop_task in done and poll_task not in done:
                    break
                updates = poll_task.result()
            backoff = cfg.initial_backoff_seconds
            if on_poll_ok is not None:
                with contextlib.suppress(Exception):
                    on_poll_ok()
        except TelegramApiError as exc:
            log.warning("telegram_poll_error", error=str(exc), backoff_seconds=backoff)
            if await _sleep_or_stop(stop_event, backoff):
                break
            backoff = min(backoff * 2.0, cfg.max_backoff_seconds)
            continue

        for update in updates:
            upd_id = update.get("update_id")
            if isinstance(upd_id, int) and not isinstance(upd_id, bool):
                offset = upd_id + 1
            try:
                await handler(update)
            except TelegramApiError as exc:
                log.warning("telegram_handler_api_error", update_id=upd_id, error=str(exc))
            except Exception as exc:
                log.exception(
                    "telegram_handler_unexpected_error",
                    update_id=upd_id,
                    error=type(exc).__name__,
                )

    if offset is not None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(
                client.get_updates(offset=offset, poll_seconds=0, allowed_updates=allowed),
                timeout=2.0,
            )

    return offset
