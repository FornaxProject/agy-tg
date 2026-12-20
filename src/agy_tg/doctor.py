"""Non-interactive preflight diagnostics for human operators and AI coding agents."""

from __future__ import annotations

import getpass
import json
import os
import platform
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from agy_tg import __version__
from agy_tg.auth import scrub_sensitive_text
from agy_tg.config import Settings
from agy_tg.host_config import load_host_configs
from agy_tg.host_types import HostConfig, HostHealth
from agy_tg.local_transport import LocalTransport
from agy_tg.service_mgr import LAUNCHD_LABEL, detect_platform
from agy_tg.ssh_transport import SshTransport
from agy_tg.tg_kit.client import TelegramClient

CheckStatus = Literal["ok", "warn", "fail", "skip"]
TelegramProbe = Callable[[Settings], Awaitable[tuple[CheckStatus, str]]]
HostProbe = Callable[[HostConfig], Awaitable[HostHealth]]

_PLACEHOLDER_TOKENS: frozenset[str] = frozenset(
    {"", "replace-with-botfather-token", "your-botfather-token"}
)


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Single diagnostic check result emitted by `agy-tg doctor`."""

    name: str
    status: CheckStatus
    detail: str
    hint: str = ""


@dataclass(frozen=True, slots=True)
class DoctorReport:
    """Structured report returned by `run_doctor`."""

    version: str
    checks: tuple[CheckResult, ...]

    @property
    def ok(self) -> bool:
        return all(c.status != "fail" for c in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "version": self.version, "checks": [asdict(c) for c in self.checks]}


def _check_python() -> CheckResult:
    return CheckResult("python", "ok", platform.python_version())


def _check_uv() -> CheckResult:
    found = shutil.which("uv")
    if found:
        return CheckResult("uv", "ok", found)
    return CheckResult("uv", "warn", "not found in PATH", hint="Install uv from astral.sh/uv.")


def _check_file_mode(name: str, path: Path) -> CheckResult | None:
    if not path.is_file():
        return None
    try:
        mode = os.stat(path).st_mode & 0o777
    except OSError as exc:
        return CheckResult(name, "fail", f"{path}: {type(exc).__name__}")
    if mode & 0o077:
        return CheckResult(
            name, "warn", f"{path} (mode {oct(mode)})", hint=f"Run: chmod 0600 {path}"
        )
    return CheckResult(name, "ok", f"{path} (mode {oct(mode)})")


def _check_env_file(env_path: Path) -> CheckResult:
    if (res := _check_file_mode("env_file", env_path)) is not None:
        return res
    if os.environ.get("AGY_TG_BOT_TOKEN"):
        return CheckResult("env_file", "ok", "configured via process environment")
    return CheckResult(
        "env_file",
        "fail",
        f"missing {env_path}",
        hint=f"Copy .env.example to {env_path} (chmod 0600) and set AGY_TG_BOT_TOKEN.",
    )


def _check_linger() -> CheckResult:
    plat = detect_platform()
    if plat == "macos":
        plist = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
        if plist.is_file():
            return CheckResult("launchd_agent", "ok", str(plist))
        return CheckResult(
            "launchd_agent",
            "warn",
            "LaunchAgent plist not installed",
            hint="Run: uv run agy-tg setup-service --install",
        )
    if plat == "wsl" and not Path("/run/systemd/system").is_dir():
        return CheckResult(
            "systemd_linger",
            "warn",
            "WSL2 running without systemd",
            hint="Enable [boot] systemd=true in /etc/wsl.conf or run agy-tg in foreground.",
        )
    try:
        user = getpass.getuser()
    except OSError:
        return CheckResult("systemd_linger", "skip", "unable to determine username")
    if (Path("/var/lib/systemd/linger") / user).is_file():
        return CheckResult("systemd_linger", "ok", f"enabled for {user}")
    return CheckResult(
        "systemd_linger",
        "warn",
        f"not enabled for {user}",
        hint=f"Run: loginctl enable-linger {user}",
    )


def _check_guest_sandbox(cfg: Settings) -> CheckResult:
    if not cfg.guest_enabled:
        return CheckResult("guest_sandbox", "skip", "disabled (AGY_TG_GUEST_ENABLED=false)")
    if detect_platform() == "macos":
        return CheckResult(
            "guest_sandbox",
            "fail",
            "Bubblewrap guest isolation requires Linux",
            hint="Set AGY_TG_GUEST_ENABLED=false on macOS.",
        )
    ctl = Path("/usr/local/libexec/agy-guest-ctl")
    missing = [
        name
        for name, present in (
            ("bwrap", shutil.which("bwrap") is not None),
            (str(ctl), ctl.is_file()),
        )
        if not present
    ]
    if missing:
        hint = (
            "Run: sudo apt-get install -y acl bubblewrap && "
            'sudo bash deploy/guest/install-guest.sh "$USER"'
        )
        return CheckResult("guest_sandbox", "fail", f"missing: {', '.join(missing)}", hint=hint)
    return CheckResult("guest_sandbox", "ok", "bwrap and agy-guest-ctl present")


async def _default_telegram_probe(cfg: Settings) -> tuple[CheckStatus, str]:
    try:
        async with TelegramClient(cfg.bot_token, proxy=cfg.proxy) as tg:
            me = await tg.call_method("getMe")
    except Exception as exc:
        return ("fail", scrub_sensitive_text(str(exc))[:180])
    if isinstance(me, dict) and me.get("username"):
        return ("ok", f"@{me['username']} (id={me.get('id', '?')})")
    return ("fail", "unexpected getMe response")


async def _default_host_probe(hcfg: HostConfig) -> HostHealth:
    transport = LocalTransport(hcfg) if hcfg.kind == "local" else SshTransport(hcfg)
    return await transport.check_health()


async def _check_hosts(cfg: Settings, *, offline: bool, host_probe: HostProbe) -> list[CheckResult]:
    out: list[CheckResult] = []
    try:
        host_cfgs = load_host_configs(cfg)
    except Exception as exc:
        return [
            CheckResult(
                "hosts_config",
                "fail",
                scrub_sensitive_text(str(exc))[:180],
                hint=f"Fix {cfg.hosts_file} (see config/hosts.toml.example).",
            )
        ]
    hmode = _check_file_mode("hosts_file", cfg.hosts_file)
    if hmode is not None and hmode.status != "ok":
        out.append(hmode)
    for hcfg in host_cfgs:
        cname = f"host:{hcfg.host_id}"
        if offline and hcfg.kind != "local":
            out.append(CheckResult(cname, "skip", "skipped (--offline)"))
            continue
        health = await host_probe(hcfg)
        if health.online:
            out.append(CheckResult(cname, "ok", f"{hcfg.kind} · {health.agy_version or 'ok'}"))
        else:
            err = scrub_sensitive_text(health.error or "unreachable")[:180]
            hint = (
                f"Verify SSH alias '{hcfg.ssh_target}' and known_hosts."
                if hcfg.kind == "ssh"
                else f"Ensure agy CLI is installed at {hcfg.agy_bin}."
            )
            out.append(CheckResult(cname, "fail", err, hint=hint))
    return out


async def run_doctor(
    *,
    offline: bool = False,
    settings: Settings | None = None,
    env_path: Path | None = None,
    telegram_probe: TelegramProbe | None = None,
    host_probe: HostProbe | None = None,
) -> DoctorReport:
    """Execute preflight checks for local runtime, Telegram API, guest sandbox, and hosts."""
    effective_env = env_path or (Path.home() / ".config" / "agy-tg" / "env")
    checks: list[CheckResult] = [_check_python(), _check_uv(), _check_env_file(effective_env)]

    cfg = settings
    if cfg is None:
        try:
            cfg = Settings()
        except ValidationError as exc:
            fields = ", ".join(str(e["loc"][0]) for e in exc.errors() if e.get("loc"))
            detail = f"invalid or missing settings ({fields or 'ValidationError'})"
            hint = f"Check {effective_env} against .env.example."
            checks.extend([CheckResult("config", "fail", detail, hint=hint), _check_linger()])
            return DoctorReport(version=__version__, checks=tuple(checks))

    token_val = cfg.bot_token.get_secret_value().strip()
    if token_val in _PLACEHOLDER_TOKENS or ":" not in token_val:
        hint = "Set a real @BotFather token in ~/.config/agy-tg/env."
        checks.append(CheckResult("bot_token", "fail", "placeholder or malformed token", hint=hint))
    else:
        checks.append(CheckResult("bot_token", "ok", "configured (redacted)"))
        if offline:
            checks.append(CheckResult("telegram_api", "skip", "skipped (--offline)"))
        else:
            tg_status, tg_detail = await (telegram_probe or _default_telegram_probe)(cfg)
            checks.append(CheckResult("telegram_api", tg_status, tg_detail))

    checks.extend([_check_linger(), _check_guest_sandbox(cfg)])
    checks.extend(
        await _check_hosts(cfg, offline=offline, host_probe=host_probe or _default_host_probe)
    )
    return DoctorReport(version=__version__, checks=tuple(checks))


def format_doctor_json(report: DoctorReport) -> str:
    """Serialize DoctorReport to formatted JSON."""
    return json.dumps(report.to_dict(), ensure_ascii=False, indent=2)


def format_doctor_text(report: DoctorReport) -> str:
    """Render a compact human-readable report for terminal output."""
    icons = {"ok": "✅", "warn": "⚠️", "fail": "❌", "skip": "⏭"}
    lines = [f"agy-tg doctor (v{report.version})"]
    for chk in report.checks:
        lines.append(f"{icons[chk.status]} {chk.name}: {chk.detail}")
        if chk.hint and chk.status in ("warn", "fail"):
            lines.append(f"   → {chk.hint}")
    lines.append("Result: PASS" if report.ok else "Result: FAIL")
    return "\n".join(lines)
