"""Hermetic tests for `agy-tg host` CLI, atomic hosts.toml editor, and tunnel configs."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from agy_tg.cli import run_cli
from agy_tg.host_toml import read_hosts_table, remove_host_entry, upsert_host_entry
from agy_tg.host_types import HostConfig, HostHealth
from agy_tg.service_mgr import render_tunnel_config


def test_hosts_toml_upsert_remove_and_0600_mode(tmp_path: Path) -> None:
    hf = tmp_path / "cfg" / "hosts.toml"
    hc = HostConfig(
        host_id="macbook",
        kind="ssh",
        label="MacBook Pro",
        ssh_target="macbook",
        agy_bin="/opt/homebrew/bin/agy",
        projects_root="~/code",
        max_live_workers=3,
    )
    upsert_host_entry(hf, hc)
    assert (os.stat(hf).st_mode & 0o777) == 0o600
    tbl = read_hosts_table(hf)
    assert "local" in tbl and "macbook" in tbl
    assert tbl["macbook"]["agy_bin"] == "/opt/homebrew/bin/agy"
    assert tbl["macbook"]["max_live_workers"] == 3

    assert remove_host_entry(hf, "macbook") is True
    assert remove_host_entry(hf, "macbook") is False
    assert "macbook" not in read_hosts_table(hf)

    with pytest.raises(ValueError, match="local"):
        remove_host_entry(hf, "local")


def test_host_cli_add_list_test_remove_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hf = tmp_path / "hosts.toml"

    async def fake_check_health(self: object) -> HostHealth:
        _ = self
        return HostHealth(online=True, latency_ms=12.5, agy_version="1.6.1")

    monkeypatch.setattr("agy_tg.host_cli.SshTransport.check_health", fake_check_health)

    rc_add = run_cli(
        [
            "host",
            "--hosts-file",
            str(hf),
            "add",
            "studio",
            "--ssh",
            "studio-alias",
            "--label",
            "Mac Studio",
            "--json",
        ]
    )
    assert rc_add == 0
    added = json.loads(capsys.readouterr().out)
    assert added["ok"] is True
    assert added["host"]["host_id"] == "studio"
    assert added["health"]["agy_version"] == "1.6.1"

    rc_list = run_cli(["host", "--hosts-file", str(hf), "list", "--json"])
    assert rc_list == 0
    listed = json.loads(capsys.readouterr().out)
    assert [h["host_id"] for h in listed["hosts"]] == ["local", "studio"]

    rc_test = run_cli(["host", "--hosts-file", str(hf), "test", "studio", "--json"])
    assert rc_test == 0
    tested = json.loads(capsys.readouterr().out)
    assert tested["ok"] is True and tested["results"][0]["host_id"] == "studio"

    rc_rm = run_cli(["host", "--hosts-file", str(hf), "remove", "studio", "--json"])
    assert rc_rm == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_tunnel_config_templates_for_linux_macos_and_wsl(
    capsys: pytest.CaptureFixture[str],
) -> None:
    mac = render_tunnel_config("macbook", primary_ssh="bridge", port=2225, platform="macos")
    assert "io.fornaxproject.agy-tg-tunnel.macbook" in mac
    assert "127.0.0.1:2225:127.0.0.1:22" in mac
    assert "HostKeyAlias macbook" in mac

    wsl = render_tunnel_config("laptop", primary_ssh="bridge", port=2223, platform="wsl")
    assert "WSL-agy-tg-keepalive" in wsl
    assert "schtasks /Create" in wsl
    assert "agy-tg-tunnel-laptop.service" in wsl

    rc = run_cli(
        [
            "host",
            "tunnel-config",
            "gpu-box",
            "--primary",
            "bridge",
            "--port",
            "2224",
            "--platform",
            "linux",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "agy-tg-tunnel-gpu-box.service" in out
    assert "Port 2224" in out
