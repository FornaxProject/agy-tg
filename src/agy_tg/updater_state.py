"""Atomic SQLite backup and restart-marker persistence for self-updates."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass(frozen=True, slots=True)
class PendingUpdate:
    """Marker persisted across restart so the new process confirms the upgrade."""

    from_version: str
    target_tag: str
    prev_commit: str
    backup_path: str
    chat_id: int
    thread_id: int
    started_at: str


def backup_sqlite_db(db_path: Path, target_tag: str, *, keep: int = 3) -> Path | None:
    """Create a 0600 online SQLite backup via sqlite3.Connection.backup() with rotation."""
    if not db_path.is_file():
        return None
    safe_tag = re.sub(r"[^A-Za-z0-9_.-]+", "_", target_tag)
    bak_path = db_path.parent / f"{db_path.name}.pre-{safe_tag}.bak"
    tmp_path = db_path.parent / f".{bak_path.name}.tmp"
    src, dst = sqlite3.connect(str(db_path)), sqlite3.connect(str(tmp_path))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    with contextlib.suppress(OSError):
        os.chmod(tmp_path, 0o600)
    tmp_path.replace(bak_path)
    backups = sorted(
        db_path.parent.glob(f"{db_path.name}.pre-*.bak"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in backups[max(1, keep) :]:
        with contextlib.suppress(OSError):
            old.unlink()
    return bak_path


def write_pending_update(path: Path, pending: PendingUpdate) -> None:
    """Atomically write the pending-update marker with mode 0600."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(pending), indent=2) + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(tmp, 0o600)
    tmp.replace(path)


def consume_pending_update(path: Path) -> PendingUpdate | None:
    """Read and delete the pending-update marker if present and valid."""
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = None
    with contextlib.suppress(OSError):
        path.unlink()
    if not isinstance(raw, dict) or not isinstance(raw.get("target_tag"), str):
        return None
    return PendingUpdate(
        from_version=str(raw.get("from_version", "")),
        target_tag=str(raw.get("target_tag", "")),
        prev_commit=str(raw.get("prev_commit", "")),
        backup_path=str(raw.get("backup_path", "")),
        chat_id=int(raw.get("chat_id", 0) or 0),
        thread_id=int(raw.get("thread_id", 0) or 0),
        started_at=str(raw.get("started_at", "")),
    )


def make_pending_marker(
    *,
    from_version: str,
    target_tag: str,
    prev_commit: str,
    backup_path: str,
    chat_id: int = 0,
    thread_id: int = 0,
) -> PendingUpdate:
    """Build a timestamped PendingUpdate marker."""
    return PendingUpdate(
        from_version=from_version,
        target_tag=target_tag,
        prev_commit=prev_commit,
        backup_path=backup_path,
        chat_id=chat_id,
        thread_id=thread_id,
        started_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )
