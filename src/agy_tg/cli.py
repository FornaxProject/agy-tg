"""Command-line entrypoint for `agy-tg` (`run`, `doctor`, `setup-systemd`, `--version`)."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from pydantic import ValidationError

from agy_tg import __version__
from agy_tg.config import Settings
from agy_tg.doctor import format_doctor_json, format_doctor_text, run_doctor
from agy_tg.host_cli import run_host_cli
from agy_tg.init_wizard import emit_init_result, run_init_wizard
from agy_tg.service_mgr import (
    LAUNCHD_LABEL,
    detect_platform,
    render_launchd_plist,
    render_systemd_unit,
)
from agy_tg.updater_apply import (
    apply_git_update,
    build_pending_marker,
    trigger_systemd_restart,
    write_pending_update,
)
from agy_tg.updater_check import ReleaseChecker
from agy_tg.updater_pkg import apply_package_update
from agy_tg.version import detect_install_kind, normalize_tag

__all__ = ["build_parser", "render_launchd_plist", "render_systemd_unit", "run_cli"]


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

    p_svc = sub.add_parser(
        "setup-service",
        help="Render or install user service (systemd on Linux/WSL, launchd on macOS).",
    )
    p_svc.add_argument("--dir", dest="work_dir", type=Path, default=None)
    p_svc.add_argument("--install", action="store_true")
    p_svc.add_argument("--platform", choices=("auto", "systemd", "launchd"), default="auto")
    p_svc.add_argument("--unit-path", type=Path, default=None)

    p_host = sub.add_parser(
        "host",
        help="Manage multi-host execution backends (list, test, add, remove, tunnel-config).",
    )
    p_host.add_argument("--hosts-file", type=Path, default=None)
    hsub = p_host.add_subparsers(dest="host_cmd", required=True)

    ph_list = hsub.add_parser("list", help="List configured execution hosts.")
    ph_list.add_argument("--json", action="store_true", dest="as_json")

    ph_test = hsub.add_parser("test", help="Probe health of one or all configured hosts.")
    ph_test.add_argument("host_id", nargs="?", default=None)
    ph_test.add_argument("--json", action="store_true", dest="as_json")

    ph_add = hsub.add_parser("add", help="Probe and add/update a remote SSH host in hosts.toml.")
    ph_add.add_argument("host_id", help="Short lowercase identifier (e.g. workstation, macbook).")
    ph_add.add_argument("--ssh", required=True, help="SSH alias or user@host.")
    ph_add.add_argument("--label", default="", help="Human-readable display name.")
    ph_add.add_argument("--projects-root", default="~/projects")
    ph_add.add_argument("--agy-bin", default="~/.local/bin/agy")
    ph_add.add_argument("--identity-file", default=None)
    ph_add.add_argument("--known-hosts", default=None)
    ph_add.add_argument("--max-workers", type=int, default=2)
    ph_add.add_argument("--pin-host-key", action="store_true")
    ph_add.add_argument("--no-probe", action="store_true")
    ph_add.add_argument("--reload", action="store_true", help="Reload running agy-tg service.")
    ph_add.add_argument("--json", action="store_true", dest="as_json")

    ph_rm = hsub.add_parser("remove", help="Remove a remote host from hosts.toml.")
    ph_rm.add_argument("host_id")
    ph_rm.add_argument("--reload", action="store_true")
    ph_rm.add_argument("--json", action="store_true", dest="as_json")

    ph_tun = hsub.add_parser("tunnel-config", help="Generate reverse SSH tunnel config.")
    ph_tun.add_argument("host_id")
    ph_tun.add_argument("--primary", required=True, help="Primary server SSH alias.")
    ph_tun.add_argument("--port", type=int, default=2222)
    ph_tun.add_argument("--platform", choices=("linux", "macos", "wsl"), default="linux")

    p_init = sub.add_parser(
        "init",
        help="Guided onboarding wizard creating ~/.config/agy-tg/env (0600) and running doctor.",
    )
    p_init.add_argument(
        "--token", default=None, help="Telegram bot token (prompted hidden if omitted)."
    )
    p_init.add_argument("--locale", default=None, help="Default UI locale (en or ru).")
    p_init.add_argument(
        "--timezone", default=None, help="IANA timezone (auto-detected if omitted)."
    )
    p_init.add_argument("--projects-root", default=None, help="Root workspace directory.")
    p_init.add_argument(
        "--env-path", type=Path, default=None, help="Override target env file path."
    )
    p_init.add_argument("--force", action="store_true", help="Overwrite existing env file.")
    p_init.add_argument(
        "--non-interactive",
        action="store_true",
        help="Fail instead of prompting when required values are omitted.",
    )
    p_init.add_argument(
        "--skip-doctor",
        action="store_true",
        help="Do not run `agy-tg doctor` immediately after saving env.",
    )

    p_upd = sub.add_parser(
        "update",
        help="Check for new GitHub Releases or apply a verified git checkout upgrade.",
    )
    p_upd.add_argument("--check", action="store_true", help="Check latest release (default).")
    p_upd.add_argument(
        "--apply", action="store_true", help="Apply upgrade with DB backup & rollback."
    )
    p_upd.add_argument("--tag", default=None, help="Explicit target release tag (e.g. v1.4.0).")
    p_upd.add_argument("--restart", action="store_true", help="Restart systemd unit after apply.")
    p_upd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    return parser


def _default_service_dir() -> Path:
    return Path.home() if detect_install_kind() == "package" else Path.cwd()


def _cmd_setup_systemd(args: argparse.Namespace) -> int:
    work_dir: Path = args.work_dir if args.work_dir is not None else _default_service_dir()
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


def _cmd_setup_service(args: argparse.Namespace) -> int:
    plat = args.platform
    if plat == "auto":
        plat = "launchd" if detect_platform() == "macos" else "systemd"
    if plat == "systemd":
        return _cmd_setup_systemd(args)
    work_dir: Path = args.work_dir if args.work_dir is not None else _default_service_dir()
    plist_text = render_launchd_plist(work_dir)
    if not args.install:
        sys.stdout.write(plist_text)
        return 0
    target: Path = (
        args.unit_path
        if args.unit_path is not None
        else Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(plist_text, encoding="utf-8")
    sys.stdout.write(
        f"Installed {target}\n"
        "Next steps:\n"
        f"  launchctl bootstrap gui/$(id -u) {target}\n"
        f"  launchctl kickstart -k gui/$(id -u)/{LAUNCHD_LABEL}\n"
    )
    return 0


def _load_update_runtime() -> tuple[str, Path, str, str | None]:
    try:
        cfg = Settings()
        return (cfg.update_repo, cfg.db_path, cfg.update_systemd_unit, cfg.proxy)
    except ValidationError:
        db_default = Path.home() / ".local" / "share" / "agy-tg" / "state.db"
        return ("FornaxProject/agy-tg", db_default, "agy-tg.service", None)


async def _cmd_update(args: argparse.Namespace) -> int:
    repo, db_path, unit, proxy = _load_update_runtime()
    checker = ReleaseChecker(
        repo=repo, state_path=db_path.parent / "update_state.json", proxy=proxy
    )
    if not args.apply:
        res = await checker.check(force=True)
        payload = {
            "ok": not res.error,
            "install_kind": detect_install_kind(),
            "current_version": res.current_version,
            "update_available": res.update_available,
            "latest": asdict(res.latest) if res.latest is not None else None,
            "checked_at": res.checked_at,
            "error": res.error,
        }
        if args.as_json:
            sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        else:
            latest_tag = res.latest.tag_name if res.latest else "unknown"
            status = "UPDATE AVAILABLE" if res.update_available else "UP TO DATE"
            if res.error:
                status = f"ERROR: {res.error}"
            sys.stdout.write(
                f"agy-tg {normalize_tag(res.current_version)} (latest: {latest_tag}) — {status}\n"
            )
        return 0 if not res.error else 1

    target_tag: str | None = args.tag
    if not target_tag:
        chk = await checker.check(force=True)
        if chk.error:
            sys.stdout.write(
                (
                    json.dumps({"ok": False, "error": chk.error})
                    if args.as_json
                    else f"Error: {chk.error}"
                )
                + "\n"
            )
            return 1
        if not chk.update_available or chk.latest is None:
            msg = {"ok": True, "detail": "already_up_to_date", "version": chk.current_version}
            sys.stdout.write((json.dumps(msg) if args.as_json else "Already up to date.") + "\n")
            return 0
        target_tag = chk.latest.tag_name

    if detect_install_kind() == "git_checkout":
        applied = await apply_git_update(target_tag, db_path=db_path)
    else:
        applied = await apply_package_update(target_tag, repo=repo, db_path=db_path, proxy=proxy)
    restarted = False
    restart_detail = ""
    if applied.ok and applied.detail == "applied" and args.restart:
        write_pending_update(db_path.parent / "update_pending.json", build_pending_marker(applied))
        restarted, restart_detail = await trigger_systemd_restart(unit)
    out_data = {**asdict(applied), "restart_triggered": restarted, "restart_detail": restart_detail}
    if args.as_json:
        sys.stdout.write(json.dumps(out_data, ensure_ascii=False, indent=2) + "\n")
    else:
        state_lbl = "OK" if applied.ok else ("ROLLED BACK" if applied.rolled_back else "FAILED")
        sys.stdout.write(f"Update {applied.target_tag}: {state_lbl} ({applied.detail})\n")
    return 0 if applied.ok else 1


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
    if args.command == "setup-service":
        return _cmd_setup_service(args)
    if args.command == "host":
        return asyncio.run(run_host_cli(args))
    if args.command == "init":
        ok, msg, target = run_init_wizard(
            env_path=args.env_path,
            bot_token=args.token,
            locale=args.locale,
            timezone=args.timezone,
            projects_root=args.projects_root,
            force=bool(args.force),
            non_interactive=bool(args.non_interactive),
        )
        rc = emit_init_result(ok, msg)
        if rc == 0 and not args.skip_doctor:
            report = asyncio.run(run_doctor(env_path=target))
            sys.stdout.write("\n" + format_doctor_text(report) + "\n")
            return 0 if report.ok else 1
        return rc
    if args.command == "update":
        return asyncio.run(_cmd_update(args))

    from agy_tg.app import run

    asyncio.run(run())
    return 0
