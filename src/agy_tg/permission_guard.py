"""Fail-closed ACP session/request_permission guard for isolated guest sessions."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import structlog

from agy_tg.acp_client import default_deny_permission
from agy_tg.attachments import is_valid_session_id

log = structlog.get_logger(__name__)

_DENIED_TOOLS: frozenset[str] = frozenset(
    {
        "send_command_input",
        "manage_task",
        "define_subagent",
        "invoke_subagent",
        "run_workflow",
        "swarm",
        "call_mcp_tool",
        "read_resource",
        "list_resources",
    }
)
_ALLOWED_SEARCH_TOOLS: frozenset[str] = frozenset({"search_web", "web_search"})
_ALLOWED_FETCH_TOOLS: frozenset[str] = frozenset({"fetch"})
_URL_KEYS: frozenset[str] = frozenset({"url", "uri", "href", "endpoint", "target_url"})
_BLOCKED_HOSTS: frozenset[str] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata",
        "metadata.google.internal",
    }
)
_BLOCKED_HOST_SUFFIXES: tuple[str, ...] = (
    ".local",
    ".internal",
    ".localhost",
    ".lan",
    ".home",
    ".arpa",
)
_ALLOWED_SANDBOX_TOOLS: frozenset[str] = frozenset(
    {
        "read_file",
        "view_file",
        "list_dir",
        "write_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "delete_file",
    }
)
_ALLOWED_SANDBOX_KINDS: frozenset[str] = frozenset({"read", "edit", "write", "delete", "move"})
_BLOCKED_CMD_RE = re.compile(
    r"(\.gemini|antigravity-oauth-token|oauth-token|settings\.json|/var/lib/agy-guest|"
    r"/proc/|\bsudo\b|\bsu\b|/home/|/root/|/etc/shadow|"
    r"127\.0\.0\.1|::1|0\.0\.0\.0|0x7f|2130706433|\blocalhost\b|\.internal\b|\.local\b|"
    r"192\.168\.|10\.\d{1,3}\.|172\.(?:1[6-9]|2\d|3[01])\.|169\.254\.169\.254|"
    r"metadata\.google\.internal|authorized_keys|id_ed25519|id_rsa|agy-guest-ctl)",
    re.IGNORECASE,
)
_PATH_KEYS: frozenset[str] = frozenset(
    {
        "path",
        "absolutepath",
        "directorypath",
        "searchpath",
        "targetfile",
        "file_path",
        "cwd",
        "source",
        "destination",
        "dest",
        "src",
        "target",
        "old_path",
        "new_path",
        "oldpath",
        "newpath",
        "from",
        "to",
        "source_path",
        "dest_path",
        "target_path",
    }
)
_BLOCKED_NAMES: frozenset[str] = frozenset(
    {
        "antigravity-oauth-token",
        "settings.json",
        "state.db",
        ".env",
        "env",
        "id_ed25519",
        "id_rsa",
        "authorized_keys",
    }
)
_BLOCKED_PARTS: frozenset[str] = frozenset({".ssh", ".gnupg", ".aws", ".config"})


def _extract_urls(obj: Any) -> list[str]:
    urls: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() in _URL_KEYS and isinstance(v, str) and v.strip():
                urls.append(v.strip())
            elif isinstance(v, dict | list):
                urls.extend(_extract_urls(v))
    elif isinstance(obj, list):
        for item in obj:
            urls.extend(_extract_urls(item))
    return urls


def is_safe_fetch_url(raw_url: str) -> bool:
    """Return True only for public http(s) URLs, blocking loopback/RFC1918/link-local SSRF."""
    try:
        parsed = urlparse(raw_url.strip())
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_HOST_SUFFIXES):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        return not all(lbl and (lbl[0].isdigit() or lbl.startswith("0x")) for lbl in labels)
    return ip.is_global and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _allow_outcome(params: dict[str, Any]) -> dict[str, Any]:
    raw_opts = params.get("options")
    if isinstance(raw_opts, list):
        for opt in raw_opts:
            if isinstance(opt, dict) and str(opt.get("kind", "")).startswith("allow"):
                opt_id = opt.get("optionId")
                if isinstance(opt_id, str) and opt_id:
                    return {"outcome": {"outcome": "selected", "optionId": opt_id}}
    return default_deny_permission(params)


def _extract_paths(obj: Any) -> list[str]:
    paths: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() in _PATH_KEYS and isinstance(v, str) and v.strip():
                paths.append(v.strip())
            elif isinstance(v, dict | list):
                paths.extend(_extract_paths(v))
    elif isinstance(obj, list):
        for item in obj:
            paths.extend(_extract_paths(item))
    return paths


class GuestPermissionGuard:
    """Denies shell/write/out-of-sandbox permissions for guest_acp sessions (fail-closed)."""

    def __init__(
        self,
        *,
        guest_data_root: Path,
        session_owner_lookup: Callable[[str], int | None],
        allow_sandbox_shell: bool = False,
        shell_allowed_lookup: Callable[[int], bool] | None = None,
    ) -> None:
        self._root = guest_data_root
        self._owner_lookup = session_owner_lookup
        self._allow_sandbox_shell = allow_sandbox_shell
        self._shell_allowed_lookup = shell_allowed_lookup

    def _can_run_shell(self, session_id: str) -> bool:
        if self._shell_allowed_lookup is not None:
            owner_uid = self._owner_lookup(session_id)
            return owner_uid is not None and owner_uid > 0 and self._shell_allowed_lookup(owner_uid)
        return self._allow_sandbox_shell

    def _scrub_own_brain_paths(self, cmd: str, session_id: str) -> str:
        """Mask only this session's brain directory (without '..') before blocklist check."""
        if not is_valid_session_id(session_id):
            return cmd
        own_brain = str(
            (self._root / ".gemini" / "antigravity-cli" / "brain" / session_id).resolve(
                strict=False
            )
        )
        pattern = re.compile(re.escape(own_brain) + r"(?:/[^\s'\"`\\;|&<>]*)?")

        def _replace(match: re.Match[str]) -> str:
            token = match.group(0)
            return token if ".." in token else "<OWN_BRAIN>"

        return pattern.sub(_replace, cmd)

    def _is_safe_shell_command(self, tc: dict[str, Any], session_id: str) -> bool:
        for key in ("args", "rawInput"):
            raw = tc.get(key)
            if isinstance(raw, dict):
                for rk, rv in raw.items():
                    if rk.lower() in ("bypasssandbox", "bypass_sandbox") and bool(rv):
                        return False
        cmd = ""
        for key in ("args", "rawInput"):
            raw = tc.get(key)
            if isinstance(raw, dict):
                for ck in ("CommandLine", "command", "cmd"):
                    if isinstance(raw.get(ck), str) and raw[ck].strip():
                        cmd = raw[ck].strip()
                        break
            if cmd:
                break
        if not cmd:
            return False
        scrubbed = self._scrub_own_brain_paths(cmd, session_id)
        return _BLOCKED_CMD_RE.search(scrubbed) is None

    def _allowed_roots(self, owner_uid: int, session_id: str) -> tuple[Path, ...]:
        user_dir = (self._root / "users" / str(owner_uid)).resolve(strict=False)
        if not is_valid_session_id(session_id):
            return (user_dir,)
        brain_dir = (self._root / ".gemini" / "antigravity-cli" / "brain" / session_id).resolve(
            strict=False
        )
        return (user_dir, brain_dir)

    def _is_path_allowed(self, raw_path: str, roots: tuple[Path, ...]) -> bool:
        try:
            cand = Path(raw_path)
            if not cand.is_absolute():
                cand = roots[0] / cand
            resolved = cand.resolve(strict=False)
        except OSError:
            return False
        if resolved.name.lower() in _BLOCKED_NAMES:
            return False
        if any(p.lower() in _BLOCKED_PARTS for p in resolved.parts):
            return False
        return any(resolved.is_relative_to(r) for r in roots)

    def evaluate(self, session_id: str, params: dict[str, Any]) -> bool:
        """Return True only for explicitly safe web, sandboxed file, or sandboxed shell actions."""
        raw_tc = params.get("toolCall")
        tc: dict[str, Any] = raw_tc if isinstance(raw_tc, dict) else {}
        name = str(tc.get("name", "")).strip().lower()
        kind = str(tc.get("kind", "")).strip().lower()
        if name in _DENIED_TOOLS:
            return False
        if name == "run_command" or kind == "execute":
            return self._can_run_shell(session_id) and self._is_safe_shell_command(tc, session_id)
        if name in _ALLOWED_SEARCH_TOOLS:
            return True
        if name in _ALLOWED_FETCH_TOOLS or kind == "fetch":
            urls = _extract_urls(tc.get("args")) + _extract_urls(tc.get("rawInput"))
            return bool(urls) and all(is_safe_fetch_url(u) for u in urls)
        if name not in _ALLOWED_SANDBOX_TOOLS and kind not in _ALLOWED_SANDBOX_KINDS:
            return False
        owner_uid = self._owner_lookup(session_id)
        if owner_uid is None or owner_uid <= 0:
            return False
        paths = _extract_paths(tc.get("args")) + _extract_paths(tc.get("rawInput"))
        if not paths:
            return False
        roots = self._allowed_roots(owner_uid, session_id)
        return all(self._is_path_allowed(p, roots) for p in paths)

    async def handle(self, session_id: str, params: dict[str, Any]) -> dict[str, Any]:
        """Async ACP permission_handler entrypoint."""
        if self.evaluate(session_id, params):
            return _allow_outcome(params)
        raw_tc = params.get("toolCall")
        tc_name = str(raw_tc.get("name", "")) if isinstance(raw_tc, dict) else ""
        tc_kind = str(raw_tc.get("kind", "")) if isinstance(raw_tc, dict) else ""
        log.warning("guest_permission_denied", session_id=session_id, tool=tc_name, kind=tc_kind)
        return default_deny_permission(params)
