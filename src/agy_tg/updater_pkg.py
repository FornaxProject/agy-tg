"""SHA-256 verified wheel/package self-update for `uv tool` and `pip` installations."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
import shutil
import sys
import tempfile
from pathlib import Path

import httpx

from agy_tg.auth import scrub_sensitive_text
from agy_tg.updater_apply import (
    ApplyResult,
    CmdRunner,
    _doctor_json_ok,
    default_cmd_runner,
    has_voice_extra,
)
from agy_tg.updater_state import backup_sqlite_db
from agy_tg.version import is_strict_release_tag, resolve_version

_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SHA256_LINE_RE = re.compile(r"^(?P<digest>[0-9a-fA-F]{64})\s+\*?(?P<name>\S+)$")
_MAX_WHEEL_BYTES = 20 * 1024 * 1024


def parse_sha256sums(raw_text: str) -> dict[str, str]:
    """Parse standard `sha256sum` output into a `{filename: lowercase_hex}` mapping."""
    out: dict[str, str] = {}
    for line in raw_text.splitlines():
        if (m := _SHA256_LINE_RE.match(line.strip())) is not None:
            out[Path(m.group("name")).name] = m.group("digest").lower()
    return out


def verify_wheel_sha256(wheel_path: Path, sums_text: str) -> bool:
    """Verify `wheel_path` SHA-256 digest against `SHA256SUMS.txt` in constant time."""
    expected = parse_sha256sums(sums_text).get(wheel_path.name)
    if not expected:
        return False
    actual = hashlib.sha256(wheel_path.read_bytes()).hexdigest().lower()
    return hmac.compare_digest(actual, expected)


def is_uv_tool_env(executable: Path | None = None) -> bool:
    """Return True when the active Python belongs to a `uv tool install` environment."""
    exe_str = str(executable or Path(sys.executable))
    return "/uv/tools/" in exe_str or (Path(sys.prefix) / "uv-receipt.toml").is_file()


def format_pkg_spec(spec: str, *, voice_extra: bool) -> str:
    """Format a valid PEP 508 requirement for a local wheel path or pinned version."""
    pkg = "agy-tg[voice]" if voice_extra else "agy-tg"
    if spec.endswith(".whl"):
        return f"{pkg} @ {Path(spec).resolve().as_uri()}"
    if spec.startswith("agy-tg=="):
        return f"{pkg}=={spec.removeprefix('agy-tg==')}"
    return f"{spec}[voice]" if voice_extra else spec


def build_pkg_install_argv(
    spec: str,
    *,
    voice_extra: bool,
    is_uv_tool: bool,
    python_exe: str | None = None,
) -> list[str]:
    """Build argv to install a verified wheel or rollback version without shell=True."""
    target = format_pkg_spec(spec, voice_extra=voice_extra)
    if is_uv_tool:
        return ["uv", "tool", "install", "--force", "--reinstall", target]
    return ["uv", "pip", "install", "--python", python_exe or sys.executable, "--reinstall", target]


def _preflight_doctor_argv(*, is_uv_tool: bool) -> list[str]:
    if is_uv_tool:
        if found := shutil.which("agy-tg"):
            return [found, "doctor", "--json", "--offline"]
        sibling = Path(sys.executable).parent / "agy-tg"
        if sibling.is_file():
            return [str(sibling), "doctor", "--json", "--offline"]
    return [sys.executable, "-m", "agy_tg", "doctor", "--json", "--offline"]


async def _download_bytes(
    client: httpx.AsyncClient, url: str, *, max_bytes: int
) -> tuple[bytes | None, str]:
    try:
        resp = await client.get(url)
    except Exception as exc:
        return (None, scrub_sensitive_text(str(exc))[:160])
    if resp.status_code != 200:
        return (None, f"HTTP {resp.status_code}")
    data = resp.content
    if len(data) > max_bytes:
        return (None, "artifact_too_large")
    return (data, "")


async def apply_package_update(
    target_tag: str,
    *,
    repo: str,
    db_path: Path,
    proxy: str | None = None,
    voice_extra: bool | None = None,
    is_uv_tool: bool | None = None,
    cmd_runner: CmdRunner | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ApplyResult:
    """Download wheel + SHA256SUMS.txt from GitHub Release, verify hash, install, and preflight."""
    cur_ver = resolve_version()
    if not is_strict_release_tag(target_tag):
        return ApplyResult(False, cur_ver, target_tag, detail="invalid_tag")
    if not _REPO_SLUG_RE.match(repo.strip()):
        return ApplyResult(False, cur_ver, target_tag, detail="invalid_repo")

    ver_clean = target_tag.lstrip("v")
    if cur_ver == ver_clean:
        return ApplyResult(True, cur_ver, target_tag, detail="already_up_to_date")

    base_url = f"https://github.com/{repo.strip()}/releases/download/{target_tag}"
    wheel_name = f"agy_tg-{ver_clean}-py3-none-any.whl"
    async with httpx.AsyncClient(
        proxy=proxy,
        transport=transport,
        follow_redirects=True,
        timeout=httpx.Timeout(30.0, connect=10.0),
    ) as client:
        sums_raw, err_s = await _download_bytes(
            client, f"{base_url}/SHA256SUMS.txt", max_bytes=65536
        )
        if sums_raw is None:
            return ApplyResult(False, cur_ver, target_tag, detail=f"sums_download_failed: {err_s}")
        whl_raw, err_w = await _download_bytes(
            client, f"{base_url}/{wheel_name}", max_bytes=_MAX_WHEEL_BYTES
        )
        if whl_raw is None:
            return ApplyResult(False, cur_ver, target_tag, detail=f"wheel_download_failed: {err_w}")

    runner = cmd_runner or default_cmd_runner
    use_voice = has_voice_extra() if voice_extra is None else voice_extra
    use_tool = is_uv_tool_env() if is_uv_tool is None else is_uv_tool

    with tempfile.TemporaryDirectory(prefix="agy-tg-upd-") as tmpdir:
        wheel_path = Path(tmpdir) / wheel_name
        wheel_path.write_bytes(whl_raw)
        sums_text = sums_raw.decode("utf-8", errors="replace")
        if not verify_wheel_sha256(wheel_path, sums_text):
            return ApplyResult(False, cur_ver, target_tag, detail="sha256_mismatch")

        bak = await asyncio.to_thread(backup_sqlite_db, db_path, target_tag)
        bak_str = str(bak) if bak is not None else ""

        install_argv = build_pkg_install_argv(
            str(wheel_path), voice_extra=use_voice, is_uv_tool=use_tool
        )
        rc, _, err = await runner(install_argv, None, 180.0)
        if rc != 0:
            return ApplyResult(
                False,
                cur_ver,
                target_tag,
                backup_path=bak_str,
                detail=f"pkg_install_failed: {scrub_sensitive_text(err.strip())[:120]}",
            )

    rc, doc_out, doc_err = await runner(_preflight_doctor_argv(is_uv_tool=use_tool), None, 30.0)
    if not _doctor_json_ok(rc, doc_out):
        rolled = False
        if cur_ver and cur_ver != "0.0.0" and "+" not in cur_ver:
            rb_argv = build_pkg_install_argv(
                f"agy-tg=={cur_ver}", voice_extra=use_voice, is_uv_tool=use_tool
            )
            rb_rc, _, _ = await runner(rb_argv, None, 180.0)
            rolled = rb_rc == 0
        reason = scrub_sensitive_text(doc_err or doc_out)[:140]
        return ApplyResult(
            False,
            cur_ver,
            target_tag,
            rolled_back=rolled,
            backup_path=bak_str,
            detail=f"doctor_failed: {reason}",
        )
    return ApplyResult(True, cur_ver, target_tag, backup_path=bak_str, detail="applied")
