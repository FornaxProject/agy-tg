"""Hermetic tests for cross-platform service managers (systemd/launchd) and OS-aware doctor."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from pydantic import SecretStr

from agy_tg.cli import run_cli
from agy_tg.config import Settings
from agy_tg.doctor import run_doctor
from agy_tg.host_types import HostConfig, HostHealth
from agy_tg.service_mgr import (
    LAUNCHD_LABEL,
    is_running_under_service_manager,
    render_launchd_plist,
    render_systemd_unit,
    service_restart_argv,
)


def test_systemd_exec_reload_and_launchd_plist_valid_xml(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    unit = render_systemd_unit(tmp_path, uv_bin="/usr/local/bin/uv")
    assert "ExecReload=/bin/kill -HUP $MAINPID" in unit
    assert "ExecStart=/usr/local/bin/uv run --directory" in unit

    plist = render_launchd_plist(tmp_path, uv_bin="/opt/homebrew/bin/uv")
    root = ET.fromstring(plist)
    assert root.tag == "plist"
    assert LAUNCHD_LABEL in plist
    assert "/opt/homebrew/bin/uv" in plist

    out_plist = tmp_path / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
    rc = run_cli(
        [
            "setup-service",
            "--platform",
            "launchd",
            "--dir",
            str(tmp_path),
            "--install",
            "--unit-path",
            str(out_plist),
        ]
    )
    assert rc == 0
    assert out_plist.is_file()
    assert "launchctl bootstrap" in capsys.readouterr().out


def test_service_manager_detection_and_restart_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    monkeypatch.delenv("XPC_SERVICE_NAME", raising=False)
    assert is_running_under_service_manager() is False

    monkeypatch.setenv("XPC_SERVICE_NAME", LAUNCHD_LABEL)
    assert is_running_under_service_manager() is True

    monkeypatch.setattr("agy_tg.service_mgr.sys.platform", "darwin")
    argv_mac = service_restart_argv("agy-tg.service")
    assert argv_mac[:3] == ["launchctl", "kickstart", "-k"]
    assert argv_mac[3].endswith(f"/{LAUNCHD_LABEL}")

    monkeypatch.setattr("agy_tg.service_mgr.sys.platform", "linux")
    assert service_restart_argv("agy-tg.service") == [
        "systemctl",
        "--user",
        "restart",
        "--no-block",
        "agy-tg.service",
    ]


@pytest.mark.asyncio
async def test_doctor_macos_uses_launchd_and_flags_guest_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "env"
    env_file.write_text("AGY_TG_BOT_TOKEN=123:secret\n", encoding="utf-8")
    env_file.chmod(0o600)
    monkeypatch.setattr("agy_tg.doctor.detect_platform", lambda: "macos")
    monkeypatch.setattr("agy_tg.doctor.Path.home", lambda: tmp_path)

    async def _host_ok(_h: HostConfig) -> HostHealth:
        return HostHealth(online=True, agy_version="1.6.1")

    cfg = Settings(
        bot_token=SecretStr("123:secret"),
        owner_id=10,
        guest_enabled=True,
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
    )
    report = await run_doctor(offline=True, settings=cfg, env_path=env_file, host_probe=_host_ok)
    by_name = {c.name: c for c in report.checks}
    assert "launchd_agent" in by_name
    assert "systemd_linger" not in by_name
    assert by_name["launchd_agent"].status == "warn"
    assert by_name["guest_sandbox"].status == "fail"
    assert "Linux" in by_name["guest_sandbox"].detail


def test_package_mode_renders_direct_binary_for_systemd_and_launchd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    unit = render_systemd_unit(tmp_path, package_mode=True, agy_tg_bin="/home/u/.local/bin/agy-tg")
    assert "ExecStart=/home/u/.local/bin/agy-tg run" in unit
    assert "--directory" not in unit
    assert "/home/u/.local/bin" in unit

    plist = render_launchd_plist(
        tmp_path, package_mode=True, agy_tg_bin="/Users/u/.local/bin/agy-tg"
    )
    root = ET.fromstring(plist)
    strings = [el.text for el in root.findall(".//array/string")]
    assert strings == ["/Users/u/.local/bin/agy-tg", "run"]

    # Auto-detection: package install without pyproject.toml uses direct binary,
    # while explicit checkout with pyproject.toml falls back to `uv run --directory`.
    monkeypatch.setattr("agy_tg.service_mgr.detect_install_kind", lambda: "package")
    monkeypatch.setattr("agy_tg.cli.detect_install_kind", lambda: "package")
    monkeypatch.setattr(
        "agy_tg.service_mgr.sys.executable", str(tmp_path / "isolated" / "bin" / "python")
    )
    monkeypatch.setattr("agy_tg.service_mgr.shutil.which", lambda name: f"/opt/bin/{name}")

    rc = run_cli(["setup-service", "--platform", "systemd"])
    assert rc == 0
    out_pkg = capsys.readouterr().out
    assert "ExecStart=/opt/bin/agy-tg run" in out_pkg
    assert "--directory" not in out_pkg

    checkout_dir = tmp_path / "checkout"
    checkout_dir.mkdir()
    (checkout_dir / "pyproject.toml").write_text("[project]\nname='agy-tg'\n", encoding="utf-8")
    unit_git = render_systemd_unit(checkout_dir, uv_bin="/usr/local/bin/uv")
    assert f"ExecStart=/usr/local/bin/uv run --directory {checkout_dir} agy-tg" in unit_git
