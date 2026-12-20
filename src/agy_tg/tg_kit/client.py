"""Minimal async Telegram Bot API client over plain httpx[socks]."""

from __future__ import annotations

import asyncio
from types import TracebackType
from typing import Any

import httpx
import structlog
from pydantic import SecretStr

log = structlog.get_logger(__name__)

_TELEGRAM_API_BASE = "https://api.telegram.org"
_MAX_RETRY_AFTER_SECONDS = 60


class TelegramApiError(RuntimeError):
    """Raised when Telegram Bot API returns an error or transport failure."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        description: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.description = description


def _extract_retry_after(resp: httpx.Response) -> int | None:
    try:
        data = resp.json()
    except ValueError:
        return None
    params = data.get("parameters") if isinstance(data, dict) else None
    wait = params.get("retry_after") if isinstance(params, dict) else None
    return int(wait) if isinstance(wait, int) and not isinstance(wait, bool) else None


def _build_text_payload(
    chat_id: int,
    text: str,
    *,
    reply_markup: dict[str, Any] | None,
    parse_mode: str,
    disable_web_page_preview: bool,
    message_id: int | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": parse_mode,
        "link_preview_options": {"is_disabled": disable_web_page_preview},
    }
    if message_id is not None:
        payload["message_id"] = message_id
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    return payload


class TelegramClient:
    """Thin async wrapper around Telegram Bot API using httpx[socks] and SecretStr."""

    def __init__(
        self,
        token: SecretStr,
        *,
        proxy: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 45.0,
        local_address: str | None = None,
        api_base: str = _TELEGRAM_API_BASE,
    ) -> None:
        self._token = token
        self._api_base = api_base.rstrip("/")
        self._owns_client = http_client is None
        timeout = httpx.Timeout(
            connect=min(10.0, timeout_seconds),
            read=timeout_seconds,
            write=min(15.0, timeout_seconds),
            pool=min(10.0, timeout_seconds),
        )
        if http_client is not None:
            self._client = http_client
        elif proxy and local_address:
            self._client = httpx.AsyncClient(
                timeout=timeout,
                transport=httpx.AsyncHTTPTransport(proxy=proxy, local_address=local_address),
            )
        elif proxy:
            self._client = httpx.AsyncClient(timeout=timeout, proxy=proxy)
        elif local_address:
            self._client = httpx.AsyncClient(
                timeout=timeout,
                transport=httpx.AsyncHTTPTransport(local_address=local_address),
            )
        else:
            self._client = httpx.AsyncClient(timeout=timeout)

    async def __aenter__(self) -> TelegramClient:
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the underlying httpx client if owned by this instance."""
        if self._owns_client:
            await self._client.aclose()

    async def _post(
        self,
        method: str,
        *,
        json_payload: dict[str, Any] | None = None,
        form_data: dict[str, str] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
    ) -> Any:
        """Call one Telegram Bot API method without ever logging the bot token."""
        url = f"{self._api_base}/bot{self._token.get_secret_value()}/{method}"
        resp: httpx.Response | None = None
        for attempt in range(2):
            try:
                if files is not None:
                    resp = await self._client.post(url, data=form_data, files=files)
                else:
                    resp = await self._client.post(url, json=json_payload)
            except httpx.HTTPError as exc:
                log.warning("telegram_http_error", method=method, error=type(exc).__name__)
                raise TelegramApiError(
                    f"Telegram transport error on {method}: {type(exc).__name__}"
                ) from None

            if resp.status_code == 429 and attempt == 0:
                wait = _extract_retry_after(resp)
                if wait is not None and 0 < wait <= _MAX_RETRY_AFTER_SECONDS:
                    log.info("telegram_retry_after", method=method, wait_seconds=wait)
                    await asyncio.sleep(wait)
                    continue
            break

        if resp is None:
            raise TelegramApiError(f"Telegram empty response on {method}")
        if resp.status_code != 200:
            desc: str | None = None
            try:
                err_data = resp.json()
                if isinstance(err_data, dict) and isinstance(err_data.get("description"), str):
                    desc = err_data["description"]
            except ValueError:
                pass
            log.warning(
                "telegram_bad_status",
                method=method,
                status=resp.status_code,
                description=desc,
            )
            detail = f": {desc}" if desc else ""
            raise TelegramApiError(
                f"Telegram HTTP {resp.status_code} on {method}{detail}",
                status_code=resp.status_code,
                description=desc,
            )

        try:
            data = resp.json()
        except ValueError:
            raise TelegramApiError(f"Telegram invalid JSON on {method}") from None

        if not isinstance(data, dict) or not data.get("ok"):
            desc_ok = (
                str(data.get("description", "unknown")) if isinstance(data, dict) else "invalid"
            )
            log.warning("telegram_api_error", method=method, description=desc_ok)
            raise TelegramApiError(
                f"Telegram API error on {method}: {desc_ok}", description=desc_ok
            )
        return data.get("result")

    async def call_method(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        """Call any Telegram Bot API JSON method."""
        return await self._post(method, json_payload=payload or {})

    async def upload_file(
        self,
        method: str,
        form_data: dict[str, str],
        files: dict[str, tuple[str, bytes, str]],
    ) -> Any:
        """Call a multipart Telegram Bot API method."""
        return await self._post(method, form_data=form_data, files=files)

    async def get_updates(
        self,
        *,
        offset: int | None = None,
        poll_seconds: int = 25,
        allowed_updates: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch incoming updates via long polling."""
        payload: dict[str, Any] = {"timeout": poll_seconds}
        if offset is not None:
            payload["offset"] = offset
        if allowed_updates is not None:
            payload["allowed_updates"] = allowed_updates
        result = await self.call_method("getUpdates", payload)
        if not isinstance(result, list):
            return []
        return [item for item in result if isinstance(item, dict)]

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = True,
    ) -> int | None:
        """Send a text message and return its message_id when present."""
        payload = _build_text_payload(
            chat_id,
            text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
            disable_web_page_preview=disable_web_page_preview,
        )
        result = await self.call_method("sendMessage", payload)
        if isinstance(result, dict) and isinstance(result.get("message_id"), int):
            return int(result["message_id"])
        return None

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = True,
    ) -> None:
        """Edit an existing text message."""
        payload = _build_text_payload(
            chat_id,
            text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
            disable_web_page_preview=disable_web_page_preview,
            message_id=message_id,
        )
        await self.call_method("editMessageText", payload)

    async def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str | None = None,
        show_alert: bool = False,
    ) -> None:
        """Acknowledge an inline keyboard callback query."""
        payload: dict[str, Any] = {
            "callback_query_id": callback_query_id,
            "show_alert": show_alert,
        }
        if text is not None:
            payload["text"] = text
        await self.call_method("answerCallbackQuery", payload)
