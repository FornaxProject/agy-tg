"""Safe Markdown-to-Telegram-HTML conversion and fence-aware chunking."""

from __future__ import annotations

import re

from agy_tg.i18n import t
from agy_tg.tg_kit.markup import chunk_text, escape_html

_CODE_BLOCK_RE = re.compile(r"```(?:[a-zA-Z0-9_+-]+)?[ \t]*\r?\n(.*?)```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\s)([^*\n<>]+?)(?<!\s)\*(?!\*)")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+)$", re.MULTILINE)
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
_FILE_LINK_RE = re.compile(r"\[([^\]]+)\]\(file://[^)\s]+\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_FENCE_LINE_RE = re.compile(r"^```([a-zA-Z0-9_+-]*)\s*$")
_TABLE_SEP_RE = re.compile(r"^\|\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?$")

_ALERT_KEYS: dict[str, str] = {
    "[!NOTE]": "turn.callout_note",
    "[!TIP]": "turn.callout_tip",
    "[!IMPORTANT]": "turn.callout_important",
    "[!WARNING]": "turn.callout_warning",
    "[!CAUTION]": "turn.callout_caution",
}


def _convert_tables(text: str, placeholders: list[str]) -> str:
    """Wrap Markdown pipe tables in compact <pre> blocks before escaping."""
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        if (
            i + 1 < len(lines)
            and lines[i].lstrip().startswith("|")
            and _TABLE_SEP_RE.match(lines[i + 1].strip())
        ):
            rows: list[list[str]] = []
            j = i
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                if j != i + 1:
                    cells = [c.strip() for c in lines[j].strip().strip("|").split("|")]
                    rows.append(cells)
                j += 1
            if rows:
                cols = max(len(r) for r in rows)
                widths = [
                    min(28, max((len(r[c]) if c < len(r) else 0) for r in rows))
                    for c in range(cols)
                ]
                rendered_rows: list[str] = []
                for r_idx, row in enumerate(rows):
                    padded = [
                        (row[c] if c < len(row) else "").ljust(widths[c]) for c in range(cols)
                    ]
                    rendered_rows.append(" | ".join(padded).rstrip())
                    if r_idx == 0 and len(rows) > 1:
                        rendered_rows.append("-+-".join("-" * w for w in widths))
                idx = len(placeholders)
                placeholders.append(f"<pre>{escape_html(chr(10).join(rendered_rows))}</pre>")
                out.append(f"\x00BLOCK{idx}\x00")
                i = j
                continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def _wrap_blockquotes(text: str, *, locale: str = "en") -> str:
    lines = text.split("\n")
    out: list[str] = []
    quote_buf: list[str] = []

    def _flush() -> None:
        if not quote_buf:
            return
        first = quote_buf[0].strip()
        if (alert_key := _ALERT_KEYS.get(first)) is not None:
            quote_buf[0] = t(alert_key, locale=locale)
        out.append("<blockquote>" + "\n".join(quote_buf) + "</blockquote>")
        quote_buf.clear()

    for line in lines:
        if line.startswith("&gt; "):
            quote_buf.append(line[5:])
        elif line == "&gt;":
            quote_buf.append("")
        else:
            _flush()
            out.append(line)
    _flush()
    return "\n".join(out)


def md_to_tg_html(text: str, *, locale: str = "en") -> str:
    """Convert common agent Markdown into safe Telegram HTML without broken tags."""
    code_blocks: list[str] = []

    def _save_block(match: re.Match[str]) -> str:
        idx = len(code_blocks)
        code_blocks.append(f"<pre><code>{escape_html(match.group(1).rstrip())}</code></pre>")
        return f"\x00BLOCK{idx}\x00"

    work = _CODE_BLOCK_RE.sub(_save_block, text)
    work = _convert_tables(work, code_blocks)
    inline_codes: list[str] = []

    def _save_inline(match: re.Match[str]) -> str:
        idx = len(inline_codes)
        inline_codes.append(f"<code>{escape_html(match.group(1))}</code>")
        return f"\x00CODE{idx}\x00"

    work = _INLINE_CODE_RE.sub(_save_inline, work)
    links: list[str] = []

    def _save_image(match: re.Match[str]) -> str:
        idx = len(links)
        alt = match.group(1).strip() or t("turn.image_alt", locale=locale)
        links.append(f"🖼 <i>{escape_html(alt)}</i>")
        return f"\x00LINK{idx}\x00"

    def _save_file_link(match: re.Match[str]) -> str:
        idx = len(links)
        links.append(f"📎 <code>{escape_html(match.group(1))}</code>")
        return f"\x00LINK{idx}\x00"

    def _save_link(match: re.Match[str]) -> str:
        idx = len(links)
        links.append(f'<a href="{escape_html(match.group(2))}">{escape_html(match.group(1))}</a>')
        return f"\x00LINK{idx}\x00"

    work = _IMAGE_RE.sub(_save_image, work)
    work = _FILE_LINK_RE.sub(_save_file_link, work)
    work = _LINK_RE.sub(_save_link, work)
    work = escape_html(work)
    work = _wrap_blockquotes(work, locale=locale)
    work = _HEADING_RE.sub(r"<b>\1</b>", work)
    work = _BOLD_RE.sub(r"<b>\1</b>", work)
    work = _ITALIC_RE.sub(r"<i>\1</i>", work)

    for idx, val in enumerate(links):
        work = work.replace(f"\x00LINK{idx}\x00", val)
    for idx, val in enumerate(inline_codes):
        work = work.replace(f"\x00CODE{idx}\x00", val)
    for idx, val in enumerate(code_blocks):
        work = work.replace(f"\x00BLOCK{idx}\x00", val)
    return work


def chunk_markdown(text: str, *, max_len: int = 3400) -> list[str]:
    """Split Markdown into chunks while keeping fenced ``` code blocks balanced."""
    raw_chunks = chunk_text(text, max_len=max_len)
    if len(raw_chunks) <= 1:
        return raw_chunks

    balanced: list[str] = []
    open_lang: str | None = None
    for part in raw_chunks:
        current = f"```{open_lang}\n{part}" if open_lang is not None else part
        fence_lang: str | None = None
        for line in current.splitlines():
            m = _FENCE_LINE_RE.match(line.strip())
            if m is not None:
                fence_lang = m.group(1) if fence_lang is None else None
        if fence_lang is not None:
            current = f"{current}\n```"
            open_lang = fence_lang
        else:
            open_lang = None
        balanced.append(current)
    return balanced
