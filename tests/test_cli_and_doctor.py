"""Hermetic tests for `agy-tg` CLI (`--version`, `doctor`, `setup-systemd`)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import SecretStr

from agy_tg.cli import render_systemd_unit, run_cli
from agy_tg.config import Settings
from agy_tg.doctor import (
    CheckResult,
    CheckStatus,
    DoctorReport,
    format_doctor_json,
    format_doctor_text,
    run_doctor,
)
from agy_tg.host_types import HostConfig, HostHealth


def _settings(
    tmp_path: Path, *, token: str = "123456:valid-secret-token", hosts_file: Path | None = None
) -> Settings:
    return Settings(
        bot_token=SecretStr(token),
        owner_id=42,
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
        hosts_file=hosts_file or (tmp_path / "hosts.toml"),
    )


@pytest.mark.asyncio
async def test_doctor_happy_path_redacts_token_and_checks_remote_hosts(tmp_path: Path) -> None:
    env_file = tmp_path / "env"
    env_file.write_text("AGY_TG_BOT_TOKEN=123456:valid-secret-token\n", encoding="utf-8")
    env_file.chmod(0o600)

    hosts_file = tmp_path / "hosts.toml"
    hosts_file.write_text(
        '[hosts.local]\nlabel = "Main"\n\n[hosts.workstation]\nkind = "ssh"\nssh_target = "ws"\n',
        encoding="utf-8",
    )
    hosts_file.chmod(0o600)

    cfg = _settings(tmp_path, hosts_file=hosts_file)

    async def _tg_ok(_s: Settings) -> tuple[CheckStatus, str]:
        return ("ok", "@demo_bot (id=99)")

    async def _host_ok(h: HostConfig) -> HostHealth:
        return HostHealth(online=True, agy_version="1.5.29" if h.kind == "local" else "1.5.30")

    report = await run_doctor(
        settings=cfg, env_path=env_file, telegram_probe=_tg_ok, host_probe=_host_ok
    )
    assert report.ok is True
    by_name = {c.name: c for c in report.checks}
    assert by_name["env_file"].status == "ok"
    assert by_name["telegram_api"].detail == "@demo_bot (id=99)"
    assert by_name["host:local"].status == "ok"
    assert by_name["host:workstation"].status == "ok"

    js = format_doctor_json(report)
    txt = format_doctor_text(report)
    assert "valid-secret-token" not in js
    assert "valid-secret-token" not in txt
    assert json.loads(js)["ok"] is True


@pytest.mark.asyncio
async def test_doctor_flags_placeholder_token_permissive_env_and_offline_remote(
    tmp_path: Path,
) -> None:
    env_file = tmp_path / "env"
    env_file.write_text("AGY_TG_BOT_TOKEN=replace-with-botfather-token\n", encoding="utf-8")
    env_file.chmod(0o644)

    hosts_file = tmp_path / "hosts.toml"
    hosts_file.write_text(
        '[hosts.ws]\nkind = "ssh"\nssh_target = "ws-alias"\n',
        encoding="utf-8",
    )
    hosts_file.chmod(0o644)

    cfg = _settings(tmp_path, token="replace-with-botfather-token", hosts_file=hosts_file)

    async def _host_probe(h: HostConfig) -> HostHealth:
        if h.kind == "local":
            return HostHealth(online=True, agy_version="1.5.29")
        return HostHealth(online=False, error="Host key verification failed")

    report = await run_doctor(settings=cfg, env_path=env_file, host_probe=_host_probe)
    assert report.ok is False
    by_name = {c.name: c for c in report.checks}
    assert by_name["env_file"].status == "warn"
    assert by_name["hosts_file"].status == "warn"
    assert by_name["bot_token"].status == "fail"
    assert by_name["host:ws"].status == "fail"
    assert "known_hosts" in by_name["host:ws"].hint


@pytest.mark.asyncio
async def test_doctor_offline_skips_network_probes(tmp_path: Path) -> None:
    env_file = tmp_path / "env"
    env_file.write_text("AGY_TG_BOT_TOKEN=123456:valid-secret-token\n", encoding="utf-8")
    env_file.chmod(0o600)
    hosts_file = tmp_path / "hosts.toml"
    hosts_file.write_text('[hosts.ws]\nkind = "ssh"\nssh_target = "ws"\n', encoding="utf-8")
    hosts_file.chmod(0o600)
    cfg = _settings(tmp_path, hosts_file=hosts_file)

    probed: list[str] = []

    async def _host_probe(h: HostConfig) -> HostHealth:
        probed.append(h.host_id)
        return HostHealth(online=True, agy_version="1.5.29")

    report = await run_doctor(offline=True, settings=cfg, env_path=env_file, host_probe=_host_probe)
    assert report.ok is True
    assert probed == ["local"]
    by_name = {c.name: c for c in report.checks}
    assert by_name["telegram_api"].status == "skip"
    assert by_name["host:ws"].status == "skip"


def test_cli_setup_systemd_and_version(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    unit = render_systemd_unit(tmp_path)
    assert f"WorkingDirectory={tmp_path.resolve()}" in unit
    assert f"uv run --directory {tmp_path.resolve()} agy-tg" in unit

    rc = run_cli(["setup-systemd", "--dir", str(tmp_path)])
    assert rc == 0
    assert str(tmp_path.resolve()) in capsys.readouterr().out

    target = tmp_path / "unit" / "agy-tg.service"
    rc_inst = run_cli(
        ["setup-systemd", "--dir", str(tmp_path), "--install", "--unit-path", str(target)]
    )
    assert rc_inst == 0
    assert target.is_file()
    out = capsys.readouterr().out
    assert "loginctl enable-linger" in out

    with pytest.raises(SystemExit) as exc:
        run_cli(["--version"])
    assert exc.value.code == 0
    assert "agy-tg " in capsys.readouterr().out


def test_cli_doctor_json_exit_codes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def _fake_pass(*, offline: bool = False) -> DoctorReport:
        _ = offline
        return DoctorReport(version="1.2.0", checks=(CheckResult("python", "ok", "3.13.0"),))

    async def _fake_fail(*, offline: bool = False) -> DoctorReport:
        _ = offline
        return DoctorReport(version="1.2.0", checks=(CheckResult("bot_token", "fail", "missing"),))

    monkeypatch.setattr("agy_tg.cli.run_doctor", _fake_pass)
    assert run_cli(["doctor", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    monkeypatch.setattr("agy_tg.cli.run_doctor", _fake_fail)
    assert run_cli(["doctor", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False
