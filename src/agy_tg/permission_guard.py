"""Fail-closed ACP session/request_permission guard for isolated guest sessions."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import structlog

from agy_tg.acp_client import default_deny_permission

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
_ALLOWED_WEB_TOOLS: frozenset[str] = frozenset({"search_web", "web_search", "fetch"})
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
_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_BLOCKED_CMD_RE = re.compile(
    r"(\.gemini|antigravity-oauth-token|oauth-token|\bsudo\b|\bsu\b|/home/|/root/|/etc/shadow|"
    r"127\.0\.0\.1|\blocalhost\b|\.internal\b|\.local\b|192\.168\.|10\.\d{1,3}\.|"
    r"172\.(?:1[6-9]|2\d|3[01])\.|169\.254\.169\.254|"
    r"metadata\.google\.internal|authorized_keys|id_ed25519|id_rsa|agy-guest-ctl)",
    re.IGNORECASE,
)
_PATH_KEYS: frozenset[str] = frozenset(
    {"path", "absolutepath", "directorypath", "searchpath", "targetfile", "file_path", "cwd"}
)
_BLOCKED_NAMES: frozenset[str] = frozenset(
    {
        "antigravity-oauth-token",
        "settings.json",
        ".env",
        "env",
        "id_ed25519",
        "id_rsa",
        "authorized_keys",
    }
)
_BLOCKED_PARTS: frozenset[str] = frozenset({".ssh", ".gnupg", ".aws", ".config"})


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
        if not session_id or ".." in session_id or not _SAFE_SESSION_ID_RE.fullmatch(session_id):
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
            if isinstance(raw, dict) and raw.get("BypassSandbox") is True:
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

    def _allowed_roots(self, owner_uid: int, session_id: str) -> tuple[Path, Path]:
        user_dir = (self._root / "users" / str(owner_uid)).resolve(strict=False)
        brain_dir = (self._root / ".gemini" / "antigravity-cli" / "brain" / session_id).resolve(
            strict=False
        )
        return user_dir, brain_dir

    def _is_path_allowed(self, raw_path: str, roots: tuple[Path, Path]) -> bool:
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
        if name in _ALLOWED_WEB_TOOLS or kind == "fetch":
            return True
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
