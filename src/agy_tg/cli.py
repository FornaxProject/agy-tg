"""Command-line entrypoint for `agy-tg` (`run`, `doctor`, `setup-systemd`, `--version`)."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
from collections.abc import Sequence
from pathlib import Path

from agy_tg import __version__
from agy_tg.doctor import format_doctor_json, format_doctor_text, run_doctor

_SYSTEMD_UNIT_TEMPLATE = """[Unit]
Description=Antigravity Telegram Bridge (agy acp)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={work_dir}
EnvironmentFile=%h/.config/agy-tg/env
Environment=PATH=%h/.local/bin:%h/.local/share/mise/shims:/usr/local/bin:/usr/bin:/bin
ExecStartPre=-/usr/bin/sudo -n /usr/local/libexec/agy-guest-ctl sync-bin
ExecStart=/usr/bin/env uv run --directory {work_dir} agy-tg
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
"""


def render_systemd_unit(work_dir: Path) -> str:
    """Render a portable `systemd --user` unit pointing to `work_dir`."""
    resolved = str(work_dir.expanduser().resolve())
    return _SYSTEMD_UNIT_TEMPLATE.format(work_dir=resolved)


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level `agy-tg` CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="agy-tg",
        description="Zero-Trust Telegram bridge for Google Antigravity (agy acp).",
    )
    parser.add_argument("--version", action="version", version=f"agy-tg {__version__}")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("run", help="Run the Telegram bridge polling loop (default).")

    p_doc = sub.add_parser(
        "doctor",
        help="Run preflight checks for env, Telegram API, guest sandbox, and hosts.",
    )
    p_doc.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    p_doc.add_argument(
        "--offline",
        action="store_true",
        help="Skip live Telegram API and remote SSH host probes.",
    )

    p_sys = sub.add_parser(
        "setup-systemd",
        help="Render or install ~/.config/systemd/user/agy-tg.service for this checkout.",
    )
    p_sys.add_argument(
        "--dir",
        dest="work_dir",
        type=Path,
        default=None,
        help="Checkout directory containing pyproject.toml (default: current working directory).",
    )
    p_sys.add_argument(
        "--install",
        action="store_true",
        help="Write the unit file to ~/.config/systemd/user/agy-tg.service.",
    )
    p_sys.add_argument(
        "--unit-path",
        type=Path,
        default=None,
        help="Override target unit file path when --install is set.",
    )
    return parser


def _cmd_setup_systemd(args: argparse.Namespace) -> int:
    work_dir: Path = args.work_dir if args.work_dir is not None else Path.cwd()
    unit_text = render_systemd_unit(work_dir)
    if not args.install:
        sys.stdout.write(unit_text)
        return 0
    target: Path = (
        args.unit_path
        if args.unit_path is not None
        else Path.home() / ".config" / "systemd" / "user" / "agy-tg.service"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(unit_text, encoding="utf-8")
    user = getpass.getuser()
    sys.stdout.write(
        f"Installed {target}\n"
        "Next steps:\n"
        "  systemctl --user daemon-reload\n"
        "  systemctl --user enable --now agy-tg.service\n"
        f"  loginctl enable-linger {user}\n"
    )
    return 0


def run_cli(argv: Sequence[str] | None = None) -> int:
    """Dispatch `agy-tg` CLI subcommands and return process exit code."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "doctor":
        report = asyncio.run(run_doctor(offline=bool(args.offline)))
        out = format_doctor_json(report) if args.as_json else format_doctor_text(report)
        sys.stdout.write(out + "\n")
        return 0 if report.ok else 1
    if args.command == "setup-systemd":
        return _cmd_setup_systemd(args)

    from agy_tg.app import run

    asyncio.run(run())
    return 0
