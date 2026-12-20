"""Hermetic tests for SHA-256 verified wheel/package self-update engine."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest

from agy_tg.updater_pkg import (
    apply_package_update,
    build_pkg_install_argv,
    format_pkg_spec,
    parse_sha256sums,
    verify_wheel_sha256,
)


def _make_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE t (x INT)")
    conn.commit()
    conn.close()


def test_sha256sums_parser_and_verification(tmp_path: Path) -> None:
    whl = tmp_path / "agy_tg-1.6.0-py3-none-any.whl"
    data = b"fake-wheel-binary-payload"
    whl.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    sums = f"{digest}  agy_tg-1.6.0-py3-none-any.whl\n"

    assert parse_sha256sums(sums) == {"agy_tg-1.6.0-py3-none-any.whl": digest}
    assert verify_wheel_sha256(whl, sums) is True
    assert verify_wheel_sha256(whl, "0" * 64 + "  agy_tg-1.6.0-py3-none-any.whl\n") is False
    assert format_pkg_spec("/tmp/a.whl", voice_extra=False) == "agy-tg @ file:///tmp/a.whl"
    assert format_pkg_spec("/tmp/a.whl", voice_extra=True) == "agy-tg[voice] @ file:///tmp/a.whl"
    assert format_pkg_spec("agy-tg==1.5.1", voice_extra=True) == "agy-tg[voice]==1.5.1"
    argv = build_pkg_install_argv("/tmp/a.whl", voice_extra=True, is_uv_tool=True)
    assert argv == [
        "uv",
        "tool",
        "install",
        "--force",
        "--reinstall",
        "agy-tg[voice] @ file:///tmp/a.whl",
    ]


@pytest.mark.asyncio
async def test_apply_package_update_rejects_tampered_wheel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agy_tg.updater_pkg.resolve_version", lambda: "1.5.1")
    db = tmp_path / "state.db"
    _make_db(db)
    called: list[list[str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text="a" * 64 + "  agy_tg-1.6.0-py3-none-any.whl\n")
        return httpx.Response(200, content=b"tampered-bytes")

    async def runner(
        argv: Sequence[str], _cwd: Path | None, _timeout: float
    ) -> tuple[int, str, str]:
        called.append(list(argv))
        return (0, "", "")

    res = await apply_package_update(
        "v1.6.0",
        repo="FornaxProject/agy-tg",
        db_path=db,
        cmd_runner=runner,
        transport=httpx.MockTransport(handler),
    )
    assert res.ok is False and res.detail == "sha256_mismatch"
    assert called == []  # fail-closed before touching environment


@pytest.mark.asyncio
async def test_apply_package_update_happy_path_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agy_tg.updater_pkg.resolve_version", lambda: "1.5.1")
    db = tmp_path / "state.db"
    _make_db(db)
    whl_bytes = b"valid-wheel-payload-1.6.0"
    digest = hashlib.sha256(whl_bytes).hexdigest()

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{digest}  agy_tg-1.6.0-py3-none-any.whl\n")
        return httpx.Response(200, content=whl_bytes)

    seen_ok: list[list[str]] = []

    async def ok_runner(
        argv: Sequence[str], _cwd: Path | None, _timeout: float
    ) -> tuple[int, str, str]:
        cmd = list(argv)
        seen_ok.append(cmd)
        if "doctor" in cmd:
            return (0, json.dumps({"ok": True}), "")
        return (0, "", "")

    ok_res = await apply_package_update(
        "v1.6.0",
        repo="FornaxProject/agy-tg",
        db_path=db,
        voice_extra=False,
        is_uv_tool=True,
        cmd_runner=ok_runner,
        transport=httpx.MockTransport(handler),
    )
    assert ok_res.ok is True and ok_res.detail == "applied"
    assert ok_res.backup_path and Path(ok_res.backup_path).is_file()
    assert seen_ok[0][:3] == ["uv", "tool", "install"]

    # Doctor failure triggers rollback to agy-tg==1.5.1
    seen_rb: list[list[str]] = []

    async def bad_doctor(
        argv: Sequence[str], _cwd: Path | None, _timeout: float
    ) -> tuple[int, str, str]:
        cmd = list(argv)
        seen_rb.append(cmd)
        if "doctor" in cmd:
            return (1, json.dumps({"ok": False}), "import error")
        return (0, "", "")

    rb_res = await apply_package_update(
        "v1.6.0",
        repo="FornaxProject/agy-tg",
        db_path=db,
        voice_extra=True,
        is_uv_tool=True,
        cmd_runner=bad_doctor,
        transport=httpx.MockTransport(handler),
    )
    assert rb_res.ok is False and rb_res.rolled_back is True
    assert any("agy-tg[voice]==1.5.1" in " ".join(c) for c in seen_rb)
