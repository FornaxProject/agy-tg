"""Telegram status cards, topic messaging helpers, and file downloads."""

from __future__ import annotations

import base64
import contextlib
import html
import re
from typing import Any

import httpx

from agy_tg.i18n import t
from agy_tg.markdown_html import chunk_markdown, md_to_tg_html
from agy_tg.tg_kit.client import TelegramApiError, TelegramClient
from agy_tg.tg_kit.markup import InlineKeyboardBuilder, escape_html

__all__ = [
    "chunk_markdown",
    "delete_message_safe",
    "download_telegram_file_b64",
    "download_telegram_file_bytes",
    "edit_message_safe",
    "md_to_tg_html",
    "render_status_html",
    "send_markdown_reply",
    "send_topic_message",
    "stop_keyboard",
]

_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")


def render_status_html(
    *,
    project_label: str,
    model: str,
    effort: str,
    elapsed_sec: float,
    steps: list[str],
    preview: str,
    focus: str = "",
    locale: str = "en",
) -> str:
    """Build compact live-progress card without raw technical tool names."""
    header = (
        f"⏳ <b>{escape_html(project_label)}</b> · "
        f"<code>{escape_html(model)} ({escape_html(effort)})</code> · {elapsed_sec:.0f}s"
    )
    parts = [header]
    if focus.strip():
        parts.append(f"🔄 <i>{escape_html(focus.strip())}</i>")
    if steps:
        recent = "\n".join(escape_html(s) for s in steps[-8:])
        parts.append(recent)
    if preview.strip():
        snippet = preview.strip()[-500:]
        parts.append(f"<i>{escape_html(snippet)}</i>")
    elif not focus.strip() and not steps:
        parts.append(t("turn.working", locale=locale))
    return "\n\n".join(parts)


def stop_keyboard(stop_cb: str, *, locale: str = "en") -> dict[str, Any]:
    btn = {
        **InlineKeyboardBuilder.callback_button(t("menu.stop", locale=locale), stop_cb),
        "style": "danger",
    }
    return {"inline_keyboard": [[btn]]}


async def send_topic_message(
    client: TelegramClient,
    chat_id: int,
    text: str,
    *,
    thread_id: int = 0,
    reply_markup: dict[str, Any] | None = None,
    parse_mode: str = "HTML",
) -> int | None:
    """Send a message supporting optional Forum Topic `message_thread_id`."""
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": parse_mode,
        "link_preview_options": {"is_disabled": True},
    }
    if thread_id > 0:
        payload["message_thread_id"] = thread_id
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    try:
        res = await client.call_method("sendMessage", payload)
    except TelegramApiError as exc:
        if parse_mode and (exc.status_code in (None, 400) or "parse" in str(exc).lower()):
            payload.pop("parse_mode", None)
            payload["text"] = html.unescape(_HTML_TAG_RE.sub("", text))
            res = await client.call_method("sendMessage", payload)
        else:
            raise
    if isinstance(res, dict) and isinstance(res.get("message_id"), int):
        return int(res["message_id"])
    return None


async def edit_message_safe(
    client: TelegramClient,
    chat_id: int,
    message_id: int,
    text: str,
    *,
    reply_markup: dict[str, Any] | None = None,
    parse_mode: str = "HTML",
) -> None:
    """Edit a message with HTML and disabled link preview, ignoring 'not modified'."""
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "link_preview_options": {"is_disabled": True},
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    try:
        await client.call_method("editMessageText", payload)
    except TelegramApiError as exc:
        if "not modified" not in str(exc).lower():
            raise


async def delete_message_safe(client: TelegramClient, chat_id: int, message_id: int) -> None:
    with contextlib.suppress(TelegramApiError):
        await client.call_method("deleteMessage", {"chat_id": chat_id, "message_id": message_id})


async def send_markdown_reply(
    client: TelegramClient,
    chat_id: int,
    markdown_text: str,
    footer_html: str,
    *,
    thread_id: int = 0,
    locale: str = "en",
) -> None:
    """Send agent response chunked cleanly, attaching .md file when very long."""
    body = markdown_text.strip() or t("turn.empty_reply", locale=locale)
    if len(body) > 12000:
        preview_chunks = chunk_markdown(body, max_len=3000)
        preview_md = preview_chunks[0] if preview_chunks else body[:3000]
        summary = (
            md_to_tg_html(preview_md, locale=locale)
            + f"\n\n{t('turn.full_reply_note', locale=locale)}\n"
            + footer_html
        )
        await send_topic_message(client, chat_id, summary, thread_id=thread_id)
        form = {"chat_id": str(chat_id), "caption": t("turn.full_reply_caption", locale=locale)}
        if thread_id > 0:
            form["message_thread_id"] = str(thread_id)
        await client.upload_file(
            "sendDocument",
            form,
            {"document": ("response.md", body.encode("utf-8"), "text/markdown")},
        )
        return

    chunks = chunk_markdown(body, max_len=3400)
    for idx, chunk in enumerate(chunks):
        rendered = md_to_tg_html(chunk, locale=locale)
        if idx == len(chunks) - 1 and footer_html:
            rendered = f"{rendered}\n\n{footer_html}"
        await send_topic_message(client, chat_id, rendered, thread_id=thread_id)


async def download_telegram_file_bytes(
    client: TelegramClient,
    bot_token: str,
    file_id: str,
    *,
    proxy: str | None = None,
    max_bytes: int | None = None,
) -> bytes:
    """Fetch a Telegram photo/file by file_id without ever exposing bot_token in errors."""
    info = await client.call_method("getFile", {"file_id": file_id})
    if (
        not isinstance(info, dict)
        or not isinstance(info.get("file_path"), str)
        or not info["file_path"]
    ):
        raise TelegramApiError("Telegram getFile returned invalid file_path")
    file_path = info["file_path"]
    url = f"https://api.telegram.org/file/bot{bot_token}/{file_path}"
    try:
        async with httpx.AsyncClient(timeout=30.0, proxy=proxy) as http:
            resp = await http.get(url)
            resp.raise_for_status()
            raw = resp.content
    except httpx.HTTPStatusError as exc:
        raise TelegramApiError(
            f"Telegram file download HTTP {exc.response.status_code}",
            status_code=exc.response.status_code,
        ) from None
    except httpx.HTTPError as exc:
        raise TelegramApiError(
            f"Telegram file download transport error: {type(exc).__name__}"
        ) from None
    if max_bytes is not None and len(raw) > max_bytes:
        raise ValueError("Downloaded file exceeds maximum size limit")
    return raw


async def download_telegram_file_b64(
    client: TelegramClient,
    bot_token: str,
    file_id: str,
    *,
    proxy: str | None = None,
) -> str:
    """Fetch a Telegram photo/file by file_id and return base64 string."""
    raw = await download_telegram_file_bytes(client, bot_token, file_id, proxy=proxy)
    return base64.b64encode(raw).decode("ascii")
