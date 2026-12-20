"""In-bot Google OAuth manager for `agy acp --login` (Admin and isolated Guest profiles)."""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import structlog

from agy_tg.config import Settings
from agy_tg.i18n import t

log = structlog.get_logger(__name__)

_OAUTH_URL_RE = re.compile(r"https://accounts\.google\.com/[^\s<>\"']+")
_AUTH_ERROR_MARKERS: tuple[str, ...] = (
    "unauthenticated",
    "invalid_grant",
    "oauth",
    "login required",
    "not logged in",
    "token expired",
    "401 unauthorized",
    "re-authenticate",
)


def is_auth_error(exc: Exception) -> bool:
    """Return True when an ACP/CLI exception indicates missing or expired Google OAuth."""
    low = str(exc).lower()
    return any(marker in low for marker in _AUTH_ERROR_MARKERS)


@dataclass(slots=True)
class _PendingOAuth:
    profile: str
    proc: asyncio.subprocess.Process
    expires_at: float


async def _terminate_proc(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), timeout=3.0)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()


class OAuthLoginManager:
    """Coordinates interactive `agy acp --login` flows without ever logging OAuth codes."""

    def __init__(
        self,
        settings: Settings,
        *,
        admin_login_cmd: tuple[str, ...] | None = None,
        guest_login_cmd: tuple[str, ...] | None = None,
        guest_logout_cmd: tuple[str, ...] | None = None,
        guest_status_cmd: tuple[str, ...] | None = None,
        admin_token_path: Path | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._cfg = settings
        self._admin_login_cmd = admin_login_cmd or (settings.agy_bin, "acp", "--login")
        self._guest_login_cmd = guest_login_cmd or (
            "sudo",
            "-n",
            "/usr/local/libexec/agy-guest-ctl",
            "login",
        )
        self._guest_logout_cmd = guest_logout_cmd or (
            "sudo",
            "-n",
            "/usr/local/libexec/agy-guest-ctl",
            "logout",
        )
        self._guest_status_cmd = guest_status_cmd or (
            "sudo",
            "-n",
            "/usr/local/libexec/agy-guest-ctl",
            "status",
        )
        self._admin_token_path = admin_token_path or (
            settings.brain_root.parent / "antigravity-oauth-token"
        )
        self._clock = clock
        self._pending: dict[tuple[int, int], _PendingOAuth] = {}

    def is_active(self, chat_id: int, thread_id: int) -> bool:
        entry = self._pending.get((chat_id, thread_id))
        return (
            entry is not None and entry.proc.returncode is None and self._clock() < entry.expires_at
        )

    def pending_profile(self, chat_id: int, thread_id: int) -> str | None:
        entry = self._pending.get((chat_id, thread_id))
        return entry.profile if entry is not None else None

    async def profile_status(self, profile: str) -> bool:
        """Return True when the selected profile has a non-empty local OAuth token."""
        if profile == "admin":
            return self._admin_token_path.is_file() and self._admin_token_path.stat().st_size > 0
        if profile == "guest":
            if not self._cfg.guest_enabled:
                return False
            try:
                proc = await asyncio.create_subprocess_exec(
                    *self._guest_status_cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10.0)
                return (
                    proc.returncode == 0
                    and stdout.decode("utf-8", errors="replace").strip() == "authenticated"
                )
            except Exception:
                return False
        return False

    async def start_login(
        self,
        chat_id: int,
        thread_id: int,
        profile: str,
        *,
        custom_cmd: tuple[str, ...] | None = None,
        ttl_sec: float = 300.0,
        locale: str = "en",
    ) -> str:
        """Spawn `agy acp --login` for profile (or remote SSH host) and return PKCE URL."""
        if custom_cmd is None and profile not in ("admin", "guest"):
            raise ValueError(f"Unknown OAuth profile: {profile}")
        if profile == "guest" and not self._cfg.guest_enabled:
            raise RuntimeError(t("auth.guest_disabled_err", locale=locale))
        await self.cancel(chat_id, thread_id)

        cmd = (
            custom_cmd
            if custom_cmd is not None
            else (self._admin_login_cmd if profile == "admin" else self._guest_login_cmd)
        )
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        url = await self._read_oauth_url(proc, timeout=20.0 if custom_cmd is not None else 15.0)
        if url is None:
            await _terminate_proc(proc)
            raise RuntimeError(t("auth.oauth_no_url", locale=locale))
        self._pending[(chat_id, thread_id)] = _PendingOAuth(
            profile=profile, proc=proc, expires_at=self._clock() + ttl_sec
        )
        log.info("oauth_login_started", profile=profile)
        return url

    async def _read_oauth_url(
        self, proc: asyncio.subprocess.Process, *, timeout: float
    ) -> str | None:
        if proc.stdout is None:
            return None
        deadline = self._clock() + timeout
        while (remaining := deadline - self._clock()) > 0:
            try:
                raw = await asyncio.wait_for(proc.stdout.readline(), timeout=remaining)
            except TimeoutError:
                return None
            if not raw:
                return None
            line = raw.decode("utf-8", errors="replace")
            if (m := _OAUTH_URL_RE.search(line)) is not None:
                return m.group(0)
        return None

    async def cleanup_expired(self) -> int:
        """Terminate and remove any expired or already exited pending OAuth subprocesses."""
        now = self._clock()
        expired_keys = [
            key
            for key, entry in list(self._pending.items())
            if now >= entry.expires_at or entry.proc.returncode is not None
        ]
        for key in expired_keys:
            entry = self._pending.pop(key, None)
            if entry is not None:
                await _terminate_proc(entry.proc)
                log.info("oauth_login_expired_cleaned", profile=entry.profile)
        return len(expired_keys)

    async def close_all(self) -> None:
        """Terminate all pending OAuth subprocesses during graceful shutdown."""
        for key in list(self._pending.keys()):
            entry = self._pending.pop(key, None)
            if entry is not None:
                await _terminate_proc(entry.proc)

    async def submit_code(
        self, chat_id: int, thread_id: int, raw_input: str, *, locale: str = "en"
    ) -> tuple[bool, str, str]:
        """Deliver pasted authorization code or redirect URL to stdin without logging it."""
        entry = self._pending.pop((chat_id, thread_id), None)
        if entry is None:
            return False, "", t("auth.oauth_no_session", locale=locale)
        if self._clock() >= entry.expires_at or entry.proc.returncode is not None:
            await _terminate_proc(entry.proc)
            return False, entry.profile, t("auth.oauth_expired", locale=locale)
        payload = raw_input.strip()
        if not payload or entry.proc.stdin is None:
            await _terminate_proc(entry.proc)
            return False, entry.profile, t("auth.oauth_empty_code", locale=locale)
        try:
            entry.proc.stdin.write((payload + "\n").encode("utf-8"))
            await entry.proc.stdin.drain()
            entry.proc.stdin.close()
            _, _ = await asyncio.wait_for(entry.proc.communicate(), timeout=30.0)
        except TimeoutError:
            await _terminate_proc(entry.proc)
            return False, entry.profile, t("auth.oauth_timeout", locale=locale)
        except OSError:
            await _terminate_proc(entry.proc)
            return False, entry.profile, t("auth.oauth_expired", locale=locale)
        ok = entry.proc.returncode == 0
        log.info("oauth_login_finished", profile=entry.profile, ok=ok)
        if ok:
            return True, entry.profile, t("auth.oauth_success", locale=locale)
        return (
            False,
            entry.profile,
            t("auth.oauth_failed_rc", locale=locale, code=entry.proc.returncode),
        )

    async def cancel(self, chat_id: int, thread_id: int) -> bool:
        """Terminate an in-progress login flow if present."""
        entry = self._pending.pop((chat_id, thread_id), None)
        if entry is None:
            return False
        await _terminate_proc(entry.proc)
        log.info("oauth_login_cancelled", profile=entry.profile)
        return True

    async def logout(self, profile: str) -> None:
        """Remove the local OAuth token for the selected profile."""
        if profile == "admin":
            self._admin_token_path.unlink(missing_ok=True)
            log.info("oauth_logout", profile="admin")
            return
        if profile == "guest":
            proc = await asyncio.create_subprocess_exec(
                *self._guest_logout_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await asyncio.wait_for(proc.wait(), timeout=10.0)
            if proc.returncode != 0:
                raise RuntimeError(f"Guest logout failed (rc={proc.returncode})")
            log.info("oauth_logout", profile="guest")
            return
        raise ValueError(f"Unknown OAuth profile: {profile}")
