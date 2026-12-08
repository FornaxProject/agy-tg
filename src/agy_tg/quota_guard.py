"""Shared-account quota overlap guard and guest consumption summary helpers."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from agy_tg.quota import QuotaRow, bucket_ids_for_model
from agy_tg.quota_limits import get_quota_usage
from agy_tg.user_store import UserStore


@dataclass(frozen=True, slots=True)
class GuestUsageEntry:
    user_id: int
    display_name: str
    used_5h_pct: float
    used_7d_pct: float
    turns: int


@dataclass(frozen=True, slots=True)
class GuestUsageSummary:
    total_5h_pct: float
    total_7d_pct: float
    total_turns: int
    entries: tuple[GuestUsageEntry, ...]


class QuotaOverlapGuard:
    """Detects whether any owner turn overlapped with a guest turn window.

    When owner and guest share the same Google account, `agy usage --json`
    deltas observed around a guest turn can include the owner's concurrent
    consumption. Checking `had_owner_overlap()` lets the guest runner avoid
    charging the owner's quota usage to the guest.
    """

    def __init__(self) -> None:
        self._active_owner_turns = 0
        self._owner_turn_seq = 0

    @property
    def owner_turns_active(self) -> int:
        return self._active_owner_turns

    @contextmanager
    def track_owner_turn(self) -> Iterator[None]:
        self._active_owner_turns += 1
        self._owner_turn_seq += 1
        try:
            yield
        finally:
            self._active_owner_turns = max(0, self._active_owner_turns - 1)
            self._owner_turn_seq += 1

    def begin_guest_window(self) -> tuple[bool, int]:
        """Capture owner activity state at the start of a guest turn."""
        return (self._active_owner_turns > 0, self._owner_turn_seq)

    def had_owner_overlap(self, window: tuple[bool, int]) -> bool:
        """Return True if an owner turn was active at any point during the guest window."""
        was_active, start_seq = window
        return was_active or self._active_owner_turns > 0 or self._owner_turn_seq != start_seq


def summarize_guest_usage(
    user_store: UserStore,
    rows: list[QuotaRow],
    *,
    default_model: str,
    limit: int = 5,
) -> GuestUsageSummary:
    """Aggregate active 5h and 7d quota share consumption across all guests."""
    by_id = {r.bucket_id: r for r in rows if r.bucket_id}
    entries: list[GuestUsageEntry] = []
    total_5h = 0.0
    total_7d = 0.0
    total_turns = 0
    for user in user_store.list_users():
        if user.role == "owner":
            continue
        model_id = user.assigned_model or default_model
        b5, bw = bucket_ids_for_model(model_id)
        r5, rw = by_id.get(b5), by_id.get(bw)
        u5 = get_quota_usage(
            user_store, user.user_id, b5, current_reset_at=r5.reset_iso if r5 else ""
        )
        u7 = get_quota_usage(
            user_store, user.user_id, bw, current_reset_at=rw.reset_iso if rw else ""
        )
        p5 = u5.used_fraction * 100.0
        p7 = u7.used_fraction * 100.0
        turns = max(u5.turns_count, u7.turns_count)
        if p5 <= 0.0 and p7 <= 0.0 and turns <= 0:
            continue
        total_5h += p5
        total_7d += p7
        total_turns += turns
        entries.append(
            GuestUsageEntry(
                user_id=user.user_id,
                display_name=user.display_name,
                used_5h_pct=p5,
                used_7d_pct=p7,
                turns=turns,
            )
        )
    entries.sort(key=lambda e: (e.used_5h_pct, e.used_7d_pct, e.turns), reverse=True)
    return GuestUsageSummary(
        total_5h_pct=total_5h,
        total_7d_pct=total_7d,
        total_turns=total_turns,
        entries=tuple(entries[:limit]),
    )
