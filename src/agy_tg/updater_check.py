"""GitHub Release checker with ETag caching, rate-limit backoff, and local state."""

from __future__ import annotations

import contextlib
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from agy_tg.auth import scrub_sensitive_text
from agy_tg.version import is_newer_version, is_strict_release_tag, resolve_version

_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_NOTES_MAX_CHARS = 700
_DEFAULT_BACKOFF_SEC = 900.0


@dataclass(frozen=True, slots=True)
class ReleaseInfo:
    """Normalized metadata for a stable GitHub Release."""

    tag_name: str
    name: str
    html_url: str
    published_at: str
    notes_excerpt: str
    has_verified_assets: bool


@dataclass(frozen=True, slots=True)
class UpdateCheckResult:
    """Result of checking or reading cached GitHub Release availability."""

    current_version: str
    latest: ReleaseInfo | None
    update_available: bool
    checked_at: str
    not_modified: bool = False
    rate_limited_until: float = 0.0
    error: str = ""


@dataclass(slots=True)
class _PersistedState:
    etag: str = ""
    last_checked_at: str = ""
    last_notified_tag: str = ""
    rate_limited_until: float = 0.0
    latest: ReleaseInfo | None = None


def _clip_notes(body: str) -> str:
    text = body.strip()
    return text if len(text) <= _NOTES_MAX_CHARS else text[: _NOTES_MAX_CHARS - 1].rstrip() + "…"


def _parse_backoff(headers: httpx.Headers, now: float) -> float:
    if (ra := headers.get("retry-after")) and ra.isdigit():
        return now + max(60.0, float(int(ra)))
    if (reset := headers.get("x-ratelimit-reset")) and reset.isdigit():
        return max(now + 60.0, float(int(reset)))
    return now + _DEFAULT_BACKOFF_SEC


def _has_verified_assets(raw_assets: Any) -> bool:
    if not isinstance(raw_assets, list):
        return False
    names = {str(a.get("name", "")) for a in raw_assets if isinstance(a, dict)}
    return "SHA256SUMS.txt" in names and any(n.endswith((".bundle", ".whl")) for n in names)


def _parse_release_payload(payload: Any) -> ReleaseInfo | None:
    if not isinstance(payload, dict) or payload.get("draft") or payload.get("prerelease"):
        return None
    tag = str(payload.get("tag_name", "")).strip()
    if not is_strict_release_tag(tag):
        return None
    html_url = str(payload.get("html_url", "")).strip()
    return ReleaseInfo(
        tag_name=tag,
        name=str(payload.get("name") or tag).strip(),
        html_url=html_url if html_url.startswith("https://") else "",
        published_at=str(payload.get("published_at", "")).strip(),
        notes_excerpt=_clip_notes(str(payload.get("body") or "")),
        has_verified_assets=_has_verified_assets(payload.get("assets")),
    )


class ReleaseChecker:
    """Rate-limit-safe GitHub Releases client with persistent ETag state."""

    def __init__(
        self,
        *,
        repo: str,
        state_path: Path,
        proxy: str | None = None,
        current_version_fn: Callable[[], str] = resolve_version,
        transport: httpx.AsyncBaseTransport | None = None,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self.repo, self.state_path, self.proxy = repo.strip(), state_path, proxy
        self._current_version_fn, self._transport, self._now = current_version_fn, transport, now_fn
        self._state = self._load_state()

    def _load_state(self) -> _PersistedState:
        if not self.state_path.is_file():
            return _PersistedState()
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return _PersistedState()
        if not isinstance(raw, dict):
            return _PersistedState()
        lr = raw.get("latest")
        latest = (
            ReleaseInfo(
                tag_name=str(lr.get("tag_name", "")),
                name=str(lr.get("name", "")),
                html_url=str(lr.get("html_url", "")),
                published_at=str(lr.get("published_at", "")),
                notes_excerpt=str(lr.get("notes_excerpt", "")),
                has_verified_assets=bool(lr.get("has_verified_assets", False)),
            )
            if isinstance(lr, dict) and isinstance(lr.get("tag_name"), str)
            else None
        )
        return _PersistedState(
            etag=str(raw.get("etag", "")),
            last_checked_at=str(raw.get("last_checked_at", "")),
            last_notified_tag=str(raw.get("last_notified_tag", "")),
            rate_limited_until=float(raw.get("rate_limited_until", 0.0) or 0.0),
            latest=latest,
        )

    def _save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(self.state_path.parent, 0o700)
        payload = {
            "etag": self._state.etag,
            "last_checked_at": self._state.last_checked_at,
            "last_notified_tag": self._state.last_notified_tag,
            "rate_limited_until": self._state.rate_limited_until,
            "latest": asdict(self._state.latest) if self._state.latest is not None else None,
        }
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)
        tmp.replace(self.state_path)

    def _build_result(
        self,
        *,
        not_modified: bool = False,
        error: str = "",
    ) -> UpdateCheckResult:
        cur = self._current_version_fn()
        latest = self._state.latest
        avail = latest is not None and is_newer_version(latest.tag_name, cur)
        return UpdateCheckResult(
            current_version=cur,
            latest=latest,
            update_available=avail,
            checked_at=self._state.last_checked_at,
            not_modified=not_modified,
            rate_limited_until=self._state.rate_limited_until,
            error=error,
        )

    def cached_result(self) -> UpdateCheckResult:
        """Return the last persisted check result without making any network calls."""
        return self._build_result()

    def should_notify(self, result: UpdateCheckResult) -> bool:
        """Return True once per newly discovered stable release tag."""
        return (
            result.update_available
            and result.latest is not None
            and result.latest.tag_name != self._state.last_notified_tag
        )

    def mark_notified(self, tag: str) -> None:
        """Record that the owner has already been notified about `tag`."""
        self._state.last_notified_tag = tag
        self._save_state()

    async def check(self, *, force: bool = False) -> UpdateCheckResult:
        """Fetch latest stable GitHub Release using ETag caching and rate-limit backoff."""
        if not _REPO_SLUG_RE.match(self.repo):
            return self._build_result(error="invalid update_repo format")
        now = self._now()
        if not force and self._state.rate_limited_until > now:
            return self._build_result(error="rate_limited")

        cur = self._current_version_fn()
        headers = {"Accept": "application/vnd.github+json", "User-Agent": f"agy-tg/{cur}"}
        if self._state.etag and self._state.latest is not None:
            headers["If-None-Match"] = self._state.etag
        url = f"https://api.github.com/repos/{self.repo}/releases/latest"
        try:
            async with httpx.AsyncClient(
                proxy=self.proxy,
                transport=self._transport,
                timeout=httpx.Timeout(15.0, connect=5.0),
                follow_redirects=True,
            ) as client:
                resp = await client.get(url, headers=headers)
        except Exception as exc:
            return self._build_result(error=scrub_sensitive_text(str(exc))[:180])

        now_iso = datetime.now(UTC).isoformat(timespec="seconds")
        if resp.status_code == 304:
            self._state.last_checked_at, self._state.rate_limited_until = now_iso, 0.0
            self._save_state()
            return self._build_result(not_modified=True)
        if resp.status_code in (403, 429):
            self._state.rate_limited_until = _parse_backoff(resp.headers, now)
            self._save_state()
            return self._build_result(error=f"HTTP {resp.status_code} rate limit")
        if resp.status_code == 404:
            self._state.last_checked_at = now_iso
            self._save_state()
            return self._build_result(error="no published releases")
        if resp.status_code >= 400:
            return self._build_result(error=f"HTTP {resp.status_code}")
        try:
            parsed = _parse_release_payload(resp.json())
        except ValueError:
            return self._build_result(error="invalid JSON response")
        self._state.last_checked_at, self._state.rate_limited_until = now_iso, 0.0
        if etag := resp.headers.get("etag"):
            self._state.etag = etag
        if parsed is not None:
            self._state.latest = parsed
        self._save_state()
        return self._build_result()
