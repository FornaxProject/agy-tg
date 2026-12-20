"""Hermetic tests for self-update apply engine, SQLite backup, rollback, and systemd trigger."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from agy_tg.updater_apply import (
    ApplyResult,
    apply_git_update,
    backup_sqlite_db,
    build_pending_marker,
    consume_pending_update,
    trigger_systemd_restart,
    write_pending_update,
)


def _make_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO t (v) VALUES ('hello')")
    conn.commit()
    conn.close()


def _make_fake_repo(root: Path) -> Path:
    (root / ".git").mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]\nname = 'agy-tg'\n", encoding="utf-8")
    return root


def test_backup_sqlite_db_creates_0600_copy_and_rotates(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    _make_db(db)
    paths: list[Path] = []
    for tag in ("v1.1.0", "v1.2.0", "v1.3.0", "v1.4.0"):
        p = backup_sqlite_db(db, tag, keep=3)
        assert p is not None and p.is_file()
        assert (os.stat(p).st_mode & 0o777) == 0o600
        paths.append(p)
        time.sleep(0.01)

    remaining = sorted(tmp_path.glob("state.db.pre-*.bak"))
    assert len(remaining) == 3
    assert paths[0] not in remaining

    conn = sqlite3.connect(str(paths[-1]))
    assert conn.execute("SELECT v FROM t").fetchone() == ("hello",)
    conn.close()


def test_pending_update_roundtrip(tmp_path: Path) -> None:
    marker_path = tmp_path / "update_pending.json"
    res = ApplyResult(
        ok=True,
        from_version="1.3.0",
        target_tag="v1.4.0",
        backup_path="/tmp/state.db.pre-v1.4.0.bak",
        prev_commit="abc123",
        detail="applied",
    )
    write_pending_update(marker_path, build_pending_marker(res, chat_id=42, thread_id=7))
    assert (os.stat(marker_path).st_mode & 0o777) == 0o600

    loaded = consume_pending_update(marker_path)
    assert loaded is not None
    assert loaded.target_tag == "v1.4.0"
    assert loaded.chat_id == 42 and loaded.thread_id == 7
    assert not marker_path.exists()
    assert consume_pending_update(marker_path) is None


@pytest.mark.asyncio
async def test_apply_git_update_happy_path_preserves_voice_extra(tmp_path: Path) -> None:
    repo = _make_fake_repo(tmp_path / "repo")
    db = tmp_path / "state.db"
    _make_db(db)
    seen: list[list[str]] = []

    async def runner(
        argv: Sequence[str], _cwd: Path | None, _timeout: float
    ) -> tuple[int, str, str]:
        cmd = list(argv)
        seen.append(cmd)
        if cmd[3:5] == ["status", "--porcelain"]:
            return (0, "", "")
        if cmd[3:5] == ["rev-parse", "HEAD"]:
            return (0, "aaa111\n", "")
        if cmd[3:5] == ["rev-parse", "--verify"]:
            return (0, "bbb222\n", "")
        if "doctor" in cmd:
            return (0, json.dumps({"ok": True, "version": "1.4.0", "checks": []}), "")
        return (0, "", "")

    res = await apply_git_update(
        "v1.4.0", db_path=db, repo_root=repo, voice_extra=True, cmd_runner=runner
    )
    assert res.ok is True
    assert res.detail == "applied"
    assert res.rolled_back is False
    assert res.backup_path and Path(res.backup_path).is_file()
    assert ["uv", "sync", "--frozen", "--extra", "voice"] in seen


@pytest.mark.asyncio
async def test_apply_git_update_rejects_dirty_worktree_and_bad_tag(tmp_path: Path) -> None:
    repo = _make_fake_repo(tmp_path / "repo")
    db = tmp_path / "state.db"

    bad = await apply_git_update("v1.4.0;rm -rf /", db_path=db, repo_root=repo)
    assert bad.ok is False and bad.detail == "invalid_tag"

    async def dirty_runner(
        _argv: Sequence[str], _cwd: Path | None, _timeout: float
    ) -> tuple[int, str, str]:
        return (0, " M src/agy_tg/app.py\n", "")

    dirty = await apply_git_update("v1.4.0", db_path=db, repo_root=repo, cmd_runner=dirty_runner)
    assert dirty.ok is False and dirty.detail == "dirty_worktree"


@pytest.mark.asyncio
async def test_apply_git_update_rolls_back_when_doctor_fails(tmp_path: Path) -> None:
    repo = _make_fake_repo(tmp_path / "repo")
    db = tmp_path / "state.db"
    _make_db(db)
    seen: list[list[str]] = []

    async def failing_doctor(
        argv: Sequence[str], _cwd: Path | None, _timeout: float
    ) -> tuple[int, str, str]:
        cmd = list(argv)
        seen.append(cmd)
        if cmd[3:5] == ["status", "--porcelain"]:
            return (0, "", "")
        if cmd[3:5] == ["rev-parse", "HEAD"]:
            return (0, "aaa111\n", "")
        if cmd[3:5] == ["rev-parse", "--verify"]:
            return (0, "bbb222\n", "")
        if "doctor" in cmd:
            return (1, json.dumps({"ok": False}), "broken import")
        return (0, "", "")

    res = await apply_git_update(
        "v1.4.0", db_path=db, repo_root=repo, voice_extra=False, cmd_runner=failing_doctor
    )
    assert res.ok is False
    assert res.rolled_back is True
    assert "doctor_failed" in res.detail
    assert any(cmd[3:6] == ["reset", "--hard", "aaa111"] for cmd in seen)


@pytest.mark.asyncio
async def test_trigger_systemd_restart_validates_unit_name() -> None:
    bad_ok, bad_msg = await trigger_systemd_restart("bad;unit")
    assert bad_ok is False and bad_msg == "invalid_unit_name"

    captured: list[list[str]] = []

    async def fake_runner(
        argv: Sequence[str], _cwd: Path | None, _timeout: float
    ) -> tuple[int, str, str]:
        captured.append(list(argv))
        return (0, "", "")

    ok, detail = await trigger_systemd_restart("agy-tg.service", cmd_runner=fake_runner)
    assert ok is True and detail == "restarting"
    assert captured == [["systemctl", "--user", "restart", "--no-block", "agy-tg.service"]]

    async def sigterm_runner(
        _argv: Sequence[str], _cwd: Path | None, _timeout: float
    ) -> tuple[int, str, str]:
        return (-15, "", "")

    ok_sig, detail_sig = await trigger_systemd_restart("agy-tg.service", cmd_runner=sigterm_runner)
    assert ok_sig is True and detail_sig == "restarting"
