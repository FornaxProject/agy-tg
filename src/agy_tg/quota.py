"""Fetch and format Antigravity model quotas via `agy usage --json`."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from agy_tg.i18n import t
from agy_tg.tg_kit.markup import escape_html

MSK = ZoneInfo("Europe/Moscow")


def resolve_timezone(tz_name: str | None) -> ZoneInfo:
    """Resolve an IANA timezone name, falling back safely to UTC."""
    if not tz_name:
        return ZoneInfo("UTC")
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return ZoneInfo("UTC")


@dataclass(frozen=True, slots=True)
class QuotaRow:
    """One quota bucket parsed from `agy usage --json` or TSV fallback."""

    group: str
    window: str
    remaining_pct: int
    reset_iso: str
    bucket_id: str = ""
    remaining_fraction: float | None = None

    @property
    def fraction(self) -> float:
        """Exact remaining quota fraction in [0.0, 1.0]."""
        if self.remaining_fraction is not None:
            return max(0.0, min(1.0, self.remaining_fraction))
        return max(0.0, min(1.0, self.remaining_pct / 100.0))

    def format_reset(
        self, *, now: datetime | None = None, tz_name: str = "UTC", locale: str = "en"
    ) -> str:
        """Format reset timestamp in the configured timezone and locale."""
        if not self.reset_iso or self.reset_iso.startswith("1970-"):
            return "—"
        tz = resolve_timezone(tz_name)
        try:
            dt = datetime.fromisoformat(self.reset_iso.replace("Z", "+00:00")).astimezone(tz)
        except ValueError:
            return self.reset_iso
        ref = (now or datetime.now(UTC)).astimezone(tz)
        delta_days = (dt.date() - ref.date()).days
        hhmm = dt.strftime("%H:%M")
        if delta_days == 0:
            return f"{t('quota.day_today', locale=locale)} {hhmm}"
        if delta_days == 1:
            return f"{t('quota.day_tomorrow', locale=locale)} {hhmm}"
        if delta_days == -1:
            return f"{t('quota.day_yesterday', locale=locale)} {hhmm}"
        if dt.year != ref.year:
            return dt.strftime("%d.%m.%Y %H:%M")
        return dt.strftime("%d.%m %H:%M")

    def format_reset_msk(self, *, now: datetime | None = None) -> str:
        """Backward-compatible helper formatting reset time in Europe/Moscow (Russian)."""
        return self.format_reset(now=now, tz_name="Europe/Moscow", locale="ru")


def parse_usage_tsv(raw: str) -> list[QuotaRow]:
    """Parse tab-separated output of `agy -p /usage`."""
    rows: list[QuotaRow] = []
    for line in raw.splitlines():
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) < 4:
            continue
        pct_str = parts[2].rstrip("%").strip()
        if not pct_str.isdigit():
            continue
        pct = int(pct_str)
        rows.append(
            QuotaRow(
                group=parts[0],
                window=parts[1],
                remaining_pct=pct,
                reset_iso=parts[3],
                remaining_fraction=pct / 100.0,
            )
        )
    return rows


def parse_usage_json(raw: str) -> list[QuotaRow]:
    """Parse structured JSON output of `agy usage --json` with float64 fractions."""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return parse_usage_tsv(raw)
    if not isinstance(payload, dict):
        return []
    cmd = payload.get("command")
    data = cmd.get("data") if isinstance(cmd, dict) else None
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        fallback = payload.get("response")
        return parse_usage_tsv(fallback) if isinstance(fallback, str) else []
    rows: list[QuotaRow] = []
    for grp in groups:
        if not isinstance(grp, dict):
            continue
        grp_name = str(grp.get("name", ""))
        buckets = grp.get("buckets")
        if not isinstance(buckets, list):
            continue
        for b in buckets:
            if not isinstance(b, dict):
                continue
            raw_frac = b.get("remaining_fraction")
            if not isinstance(raw_frac, int | float):
                continue
            frac = max(0.0, min(1.0, float(raw_frac)))
            rows.append(
                QuotaRow(
                    group=grp_name,
                    window=str(b.get("name") or b.get("window") or ""),
                    remaining_pct=round(frac * 100),
                    reset_iso=str(b.get("reset_time", "")),
                    bucket_id=str(b.get("id", "")),
                    remaining_fraction=frac,
                )
            )
    return rows


def bucket_ids_for_model(model_id: str) -> tuple[str, str]:
    """Map a model ID to its (5h_bucket_id, weekly_bucket_id) quota pair."""
    low = model_id.lower()
    if any(tok in low for tok in ("claude", "gpt", "opus", "sonnet", "3p")):
        return ("3p-5h", "3p-weekly")
    return ("gemini-5h", "gemini-weekly")


def _bar(pct: int, width: int = 10) -> str:
    filled = max(0, min(width, round(pct * width / 100)))
    return "█" * filled + "░" * (width - filled)


def format_quota_html(
    rows: list[QuotaRow],
    *,
    now: datetime | None = None,
    tz_name: str = "UTC",
    locale: str = "en",
) -> str:
    """Render quota rows into a compact Telegram HTML card."""
    if not rows:
        return t("quota.unavailable", locale=locale)
    cur_now = now or datetime.now(UTC)
    lines = [t("quota.title", locale=locale)]
    current_group = ""
    reset_lbl = t("quota.reset_label", locale=locale)
    for row in rows:
        if row.group != current_group:
            current_group = row.group
            lines.append(f"\n<b>{escape_html(current_group)}</b>")
        short_win = "5h" if "Five Hour" in row.window else "7d"
        icon = "🟢" if row.remaining_pct >= 35 else ("🟡" if row.remaining_pct >= 15 else "🔴")
        reset = escape_html(row.format_reset(now=cur_now, tz_name=tz_name, locale=locale))
        lines.append(
            f"{icon} <code>{short_win}</code> <code>{_bar(row.remaining_pct)}</code> "
            f"<b>{row.remaining_pct}%</b> · {reset_lbl} {reset}"
        )
    now_local = cur_now.astimezone(resolve_timezone(tz_name)).strftime("%H:%M")
    lines.append(f"\n{t('quota.updated_at', locale=locale, time=now_local)}")
    return "\n".join(lines)


async def fetch_quota_cmd(cmd: tuple[str, ...], timeout: float = 25.0) -> list[QuotaRow]:
    """Run a quota command returning `agy usage --json` output and parse structured buckets."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError(f"{cmd[0]} usage timed out") from None
    if proc.returncode != 0:
        err = stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"{cmd[0]} usage failed ({proc.returncode}): {err[:200]}")
    return parse_usage_json(stdout.decode("utf-8", errors="replace"))


async def fetch_quota(agy_bin: str, timeout: float = 25.0) -> list[QuotaRow]:
    """Run `agy usage --json` asynchronously and parse structured quota buckets."""
    return await fetch_quota_cmd((agy_bin, "usage", "--json"), timeout=timeout)
