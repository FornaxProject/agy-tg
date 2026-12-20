"""Transactional self-update engine with SQLite backup, preflight, rollback, and systemd restart."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from agy_tg.auth import scrub_sensitive_text
from agy_tg.service_mgr import is_running_under_service_manager, service_restart_argv
from agy_tg.updater_state import (
    PendingUpdate,
    backup_sqlite_db,
    consume_pending_update,
    make_pending_marker,
    write_pending_update,
)
from agy_tg.version import detect_repo_root, is_strict_release_tag, resolve_version

__all__ = [
    "ApplyResult",
    "CmdRunner",
    "PendingUpdate",
    "apply_git_update",
    "backup_sqlite_db",
    "build_pending_marker",
    "consume_pending_update",
    "default_cmd_runner",
    "has_voice_extra",
    "is_running_under_systemd",
    "trigger_systemd_restart",
    "write_pending_update",
]

CmdRunner = Callable[[Sequence[str], Path | None, float], Awaitable[tuple[int, str, str]]]
_UNIT_NAME_RE = re.compile(r"^[A-Za-z0-9_.@-]+$")


@dataclass(frozen=True, slots=True)
class ApplyResult:
    """Outcome of an automated self-update attempt."""

    ok: bool
    from_version: str
    target_tag: str
    rolled_back: bool = False
    backup_path: str = ""
    prev_commit: str = ""
    restart_triggered: bool = False
    detail: str = ""


def has_voice_extra() -> bool:
    """Detect whether the optional `[voice]` extra (`faster-whisper`) is installed."""
    return importlib.util.find_spec("faster_whisper") is not None


def is_running_under_systemd() -> bool:
    """Return True when running under systemd (`INVOCATION_ID`) or macOS launchd."""
    return is_running_under_service_manager()


async def default_cmd_runner(
    argv: Sequence[str], cwd: Path | None, timeout: float
) -> tuple[int, str, str]:
    """Run an argv command without a shell and enforce a strict timeout."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd) if cwd is not None else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        return (124, "", f"command timed out after {int(timeout)}s")
    return (
        proc.returncode if proc.returncode is not None else 1,
        out_b.decode("utf-8", errors="replace"),
        err_b.decode("utf-8", errors="replace"),
    )


def _sync_argv(voice_extra: bool) -> list[str]:
    return (
        ["uv", "sync", "--frozen", "--extra", "voice"]
        if voice_extra
        else ["uv", "sync", "--frozen"]
    )


async def _git(
    runner: CmdRunner, root: Path, *args: str, timeout: float = 15.0
) -> tuple[int, str, str]:
    return await runner(["git", "-C", str(root), *args], root, timeout)


async def _rollback(runner: CmdRunner, root: Path, prev_commit: str, voice_extra: bool) -> bool:
    rc1, _, _ = await _git(runner, root, "reset", "--hard", prev_commit, timeout=30.0)
    rc2, _, _ = await runner(_sync_argv(voice_extra), root, 180.0)
    return rc1 == 0 and rc2 == 0


def _doctor_json_ok(rc: int, stdout: str) -> bool:
    if rc != 0:
        return False
    with contextlib.suppress(ValueError):
        parsed = json.loads(stdout)
        return isinstance(parsed, dict) and parsed.get("ok") is True
    return False


async def apply_git_update(
    target_tag: str,
    *,
    db_path: Path,
    repo_root: Path | None = None,
    voice_extra: bool | None = None,
    cmd_runner: CmdRunner | None = None,
) -> ApplyResult:
    """Fast-forward a clean git checkout to `target_tag`, sync deps, verify doctor, or rollback."""
    cur_ver = resolve_version(repo_root=repo_root)
    if not is_strict_release_tag(target_tag):
        return ApplyResult(False, cur_ver, target_tag, detail="invalid_tag")
    root = detect_repo_root(repo_root)
    if root is None:
        return ApplyResult(False, cur_ver, target_tag, detail="not_git_checkout")
    runner = cmd_runner or default_cmd_runner
    use_voice = has_voice_extra() if voice_extra is None else voice_extra

    rc, out, err = await _git(runner, root, "status", "--porcelain")
    if rc != 0:
        return ApplyResult(
            False, cur_ver, target_tag, detail=scrub_sensitive_text(err or out)[:180]
        )
    if out.strip():
        return ApplyResult(False, cur_ver, target_tag, detail="dirty_worktree")

    rc, head_out, _ = await _git(runner, root, "rev-parse", "HEAD")
    prev = head_out.strip()
    if rc != 0 or not prev:
        return ApplyResult(False, cur_ver, target_tag, detail="git_head_failed")

    rc, _, err = await _git(runner, root, "fetch", "--tags", "--force", "origin", timeout=60.0)
    if rc != 0:
        return ApplyResult(
            False, cur_ver, target_tag, detail=f"git_fetch_failed: {err.strip()[:140]}"
        )

    rc, tag_sha, _ = await _git(
        runner, root, "rev-parse", "--verify", f"refs/tags/{target_tag}^{{commit}}"
    )
    sha = tag_sha.strip()
    if rc != 0 or not sha:
        return ApplyResult(False, cur_ver, target_tag, detail="tag_not_found")
    if sha == prev:
        return ApplyResult(True, cur_ver, target_tag, prev_commit=prev, detail="already_up_to_date")

    rc, _, _ = await _git(runner, root, "merge-base", "--is-ancestor", prev, sha)
    if rc != 0:
        return ApplyResult(False, cur_ver, target_tag, prev_commit=prev, detail="non_fast_forward")

    bak = await asyncio.to_thread(backup_sqlite_db, db_path, target_tag)
    bak_str = str(bak) if bak is not None else ""

    for label, cmd, timeout in (
        ("git_merge_failed", ["git", "-C", str(root), "merge", "--ff-only", sha], 30.0),
        ("uv_sync_failed", _sync_argv(use_voice), 180.0),
    ):
        rc, _, err = await runner(cmd, root, timeout)
        if rc != 0:
            rolled = await _rollback(runner, root, prev, use_voice)
            return ApplyResult(
                False,
                cur_ver,
                target_tag,
                rolled,
                bak_str,
                prev,
                detail=f"{label}: {err.strip()[:120]}",
            )

    rc, doc_out, doc_err = await runner(
        ["uv", "run", "--directory", str(root), "agy-tg", "doctor", "--json", "--offline"],
        root,
        30.0,
    )
    if not _doctor_json_ok(rc, doc_out):
        rolled = await _rollback(runner, root, prev, use_voice)
        reason = scrub_sensitive_text(doc_err or doc_out)[:140]
        return ApplyResult(
            False, cur_ver, target_tag, rolled, bak_str, prev, detail=f"doctor_failed: {reason}"
        )
    return ApplyResult(True, cur_ver, target_tag, False, bak_str, prev, detail="applied")


async def trigger_systemd_restart(
    unit: str, *, cmd_runner: CmdRunner | None = None
) -> tuple[bool, str]:
    """Ask systemd --user (or macOS launchd) to restart the service asynchronously."""
    if not _UNIT_NAME_RE.match(unit):
        return (False, "invalid_unit_name")
    runner = cmd_runner or default_cmd_runner
    rc, _, err = await runner(service_restart_argv(unit), None, 15.0)
    if rc in (0, -15, 143):
        return (True, "restarting")
    return (False, scrub_sensitive_text(err.strip())[:160] or f"exit {rc}")


def build_pending_marker(
    result: ApplyResult, *, chat_id: int = 0, thread_id: int = 0
) -> PendingUpdate:
    """Create a PendingUpdate marker from a successful ApplyResult."""
    return make_pending_marker(
        from_version=result.from_version,
        target_tag=result.target_tag,
        prev_commit=result.prev_commit,
        backup_path=result.backup_path,
        chat_id=chat_id,
        thread_id=thread_id,
    )
