"""Per-user 5-hour and weekly quota-share persistence and enforcement."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from agy_tg.i18n import t
from agy_tg.quota import QuotaRow, bucket_ids_for_model
from agy_tg.tg_kit.markup import escape_html
from agy_tg.user_store import UserRecord, UserStore


@dataclass(frozen=True, slots=True)
class QuotaUsageRecord:
    """Per-user accumulated fraction consumed inside one Antigravity quota window."""

    user_id: int
    bucket_id: str
    window_reset_at: str
    used_fraction: float
    turns_count: int
    tokens_used: int


@dataclass(frozen=True, slots=True)
class QuotaCheckResult:
    """Outcome of checking a guest user's 5h and weekly quota allowances."""

    allowed: bool
    reason_html: str = ""
    before_buckets: dict[str, QuotaRow] = field(default_factory=dict)


def get_quota_usage(
    user_store: UserStore, user_id: int, bucket_id: str, *, current_reset_at: str
) -> QuotaUsageRecord:
    """Read accumulated usage for user_id in bucket_id, resetting when window_reset_at advances."""
    row = user_store.conn.execute(
        "SELECT user_id, bucket_id, window_reset_at, used_fraction, turns_count, tokens_used "
        "FROM user_quota_usage WHERE user_id = ? AND bucket_id = ?",
        (user_id, bucket_id),
    ).fetchone()
    if row is None or (current_reset_at and str(row[2]) != current_reset_at):
        return QuotaUsageRecord(user_id, bucket_id, current_reset_at, 0.0, 0, 0)
    return QuotaUsageRecord(
        user_id=int(str(row[0])),
        bucket_id=str(row[1]),
        window_reset_at=str(row[2]),
        used_fraction=float(str(row[3])),
        turns_count=int(str(row[4])),
        tokens_used=int(str(row[5])),
    )


def add_quota_usage(
    user_store: UserStore,
    user_id: int,
    bucket_id: str,
    *,
    window_reset_at: str,
    delta_fraction: float,
    tokens: int,
) -> QuotaUsageRecord:
    """Accumulate quota delta for (user_id, bucket_id), auto-resetting on a new window."""
    prev = get_quota_usage(user_store, user_id, bucket_id, current_reset_at=window_reset_at)
    new_frac = max(0.0, prev.used_fraction + max(0.0, delta_fraction))
    new_turns = prev.turns_count + 1
    new_tokens = prev.tokens_used + max(0, tokens)
    user_store.conn.execute(
        """
        INSERT INTO user_quota_usage
            (user_id, bucket_id, window_reset_at, used_fraction, turns_count, tokens_used)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, bucket_id) DO UPDATE SET
            window_reset_at = excluded.window_reset_at,
            used_fraction = excluded.used_fraction,
            turns_count = excluded.turns_count,
            tokens_used = excluded.tokens_used
        """,
        (user_id, bucket_id, window_reset_at, new_frac, new_turns, new_tokens),
    )
    user_store.conn.commit()
    return QuotaUsageRecord(user_id, bucket_id, window_reset_at, new_frac, new_turns, new_tokens)


def _index_buckets(rows: list[QuotaRow]) -> dict[str, QuotaRow]:
    return {r.bucket_id: r for r in rows if r.bucket_id}


def _window_still_active(reset_at: str, *, now: datetime | None = None) -> bool:
    """Return True when a persisted quota window has not yet passed its reset timestamp."""
    if not reset_at:
        return True
    try:
        dt = datetime.fromisoformat(reset_at.replace("Z", "+00:00"))
    except ValueError:
        return True
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt > (now or datetime.now(UTC))


def check_guest_quota(
    *,
    user: UserRecord,
    model_id: str,
    rows: list[QuotaRow],
    user_store: UserStore,
    now: datetime | None = None,
    tz_name: str = "UTC",
    locale: str = "en",
    fetch_failed: bool = False,
) -> QuotaCheckResult:
    """Verify user has not exhausted their 5h or weekly share of the model's quota group."""
    by_id = _index_buckets(rows)
    b5, bw = bucket_ids_for_model(model_id)
    before: dict[str, QuotaRow] = {}
    checks = (
        (b5, user.limit_5h_pct, t("quota.window_5h_adj", locale=locale)),
        (bw, user.limit_weekly_pct, t("quota.window_7d_adj", locale=locale)),
    )
    for bid, limit_pct, label in checks:
        row = by_id.get(bid)
        if row is None:
            if limit_pct > 0.0:
                usage = get_quota_usage(user_store, user.user_id, bid, current_reset_at="")
                used_pct = usage.used_fraction * 100.0
                if used_pct >= limit_pct and (
                    fetch_failed or _window_still_active(usage.window_reset_at, now=now)
                ):
                    return QuotaCheckResult(
                        allowed=False,
                        reason_html=t(
                            "quota.personal_exhausted",
                            locale=locale,
                            window=label,
                            used=used_pct,
                            limit=limit_pct,
                            reset=escape_html(usage.window_reset_at or "—"),
                        ),
                        before_buckets=before,
                    )
            continue
        before[bid] = row
        reset_str = escape_html(row.format_reset(now=now, tz_name=tz_name, locale=locale))
        if row.fraction <= 0.0:
            return QuotaCheckResult(
                allowed=False,
                reason_html=t(
                    "quota.shared_exhausted", locale=locale, window=label, reset=reset_str
                ),
                before_buckets=before,
            )
        if limit_pct <= 0.0:
            continue
        usage = get_quota_usage(user_store, user.user_id, bid, current_reset_at=row.reset_iso)
        used_pct = usage.used_fraction * 100.0
        if used_pct >= limit_pct:
            return QuotaCheckResult(
                allowed=False,
                reason_html=t(
                    "quota.personal_exhausted",
                    locale=locale,
                    window=label,
                    used=used_pct,
                    limit=limit_pct,
                    reset=reset_str,
                ),
                before_buckets=before,
            )
    return QuotaCheckResult(allowed=True, before_buckets=before)


def record_guest_quota_delta(
    *,
    user_id: int,
    model_id: str,
    before_buckets: dict[str, QuotaRow],
    after_rows: list[QuotaRow],
    tokens: int,
    user_store: UserStore,
    before_fetch_ok: bool = True,
) -> dict[str, float]:
    """Compute exact float64 quota delta (before - after) and attribute it to user_id."""
    after_by_id = _index_buckets(after_rows)
    b5, bw = bucket_ids_for_model(model_id)
    deltas: dict[str, float] = {}
    for key, bid in (("5h", b5), ("weekly", bw)):
        after = after_by_id.get(bid)
        if after is None:
            continue
        before = before_buckets.get(bid)
        if before is None:
            delta = 0.0 if not before_fetch_ok else max(0.0, 1.0 - after.fraction)
        elif before.reset_iso and before.reset_iso != after.reset_iso:
            baseline = 1.0 if not before.reset_iso.startswith("1970-") else before.fraction
            delta = max(0.0, baseline - after.fraction)
        else:
            delta = max(0.0, before.fraction - after.fraction)
        add_quota_usage(
            user_store,
            user_id,
            bid,
            window_reset_at=after.reset_iso,
            delta_fraction=delta,
            tokens=tokens,
        )
        deltas[key] = delta
    return deltas


def format_user_quota_summary(
    user: UserRecord, model_id: str, rows: list[QuotaRow], user_store: UserStore
) -> str:
    """Format compact 5h/7d usage summary for admin user card."""
    by_id = _index_buckets(rows)
    b5, bw = bucket_ids_for_model(model_id)
    parts: list[str] = []
    for lbl, bid, cap in (("5h", b5, user.limit_5h_pct), ("7d", bw, user.limit_weekly_pct)):
        row = by_id.get(bid)
        reset_iso = row.reset_iso if row is not None else ""
        usage = get_quota_usage(user_store, user.user_id, bid, current_reset_at=reset_iso)
        cap_str = "∞" if cap <= 0 else f"{cap:.0f}%"
        parts.append(f"{lbl}: {usage.used_fraction * 100.0:.1f}%/{cap_str}")
    return " · ".join(parts)


def _quota_bar(remaining_share_pct: float) -> tuple[str, str]:
    pct = max(0.0, min(100.0, remaining_share_pct))
    filled = round(pct / 10.0)
    bar = "█" * filled + "░" * (10 - filled)
    icon = "🟢" if pct >= 50.0 else ("🟡" if pct >= 20.0 else "🔴")
    return icon, bar


def render_guest_quota_html(
    user: UserRecord,
    model_id: str,
    rows: list[QuotaRow],
    user_store: UserStore,
    *,
    now: datetime | None = None,
    tz_name: str = "UTC",
    locale: str = "en",
) -> str:
    """Render a guest's personal 5h/7d quota card without exposing global pool details."""
    by_id = _index_buckets(rows)
    b5, bw = bucket_ids_for_model(model_id)
    lines = [
        t("quota.my_limit_title", locale=locale),
        "",
        t("quota.my_limit_model", locale=locale, model=escape_html(model_id)),
        "",
    ]
    windows = (
        (t("quota.window_5h", locale=locale), b5, user.limit_5h_pct),
        (t("quota.window_7d", locale=locale), bw, user.limit_weekly_pct),
    )
    for label, bid, cap in windows:
        row = by_id.get(bid)
        reset_iso = row.reset_iso if row is not None else ""
        reset_lbl = (
            escape_html(row.format_reset(now=now, tz_name=tz_name, locale=locale))
            if row is not None
            else "—"
        )
        usage = get_quota_usage(user_store, user.user_id, bid, current_reset_at=reset_iso)
        used_pct = usage.used_fraction * 100.0
        if row is not None and row.fraction <= 0.0:
            lines.append(t("quota.pool_exhausted", locale=locale, label=label, reset=reset_lbl))
            continue
        if cap <= 0.0:
            lines.append(
                t(
                    "quota.unlimited",
                    locale=locale,
                    label=label,
                    turns=usage.turns_count,
                    reset=reset_lbl,
                )
            )
            continue
        rem_share = max(0.0, min(100.0, ((cap - used_pct) / cap) * 100.0))
        icon, bar = _quota_bar(rem_share)
        detail = t(
            "quota.used_detail",
            locale=locale,
            used=used_pct,
            cap=cap,
            turns=usage.turns_count,
            reset=reset_lbl,
        )
        lines.append(
            f"{icon} <b>{label}:</b> <code>[{bar}]</code> <b>{rem_share:.0f}%</b>\n{detail}"
        )
    return "\n".join(lines)
