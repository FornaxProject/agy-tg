"""CLI handlers for `agy-tg host` (`list`, `test`, `add`, `remove`, `tunnel-config`)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from agy_tg.config import Settings
from agy_tg.host_config import load_host_configs
from agy_tg.host_toml import read_hosts_table, remove_host_entry, upsert_host_entry
from agy_tg.host_types import LOCAL_HOST_ID, HostConfig
from agy_tg.local_transport import LocalTransport
from agy_tg.service_mgr import render_tunnel_config
from agy_tg.ssh_transport import SshTransport


def _load_settings_or_default(
    hosts_file_override: Path | None = None,
) -> tuple[Path, Settings | None]:
    default_hf = Path.home() / ".config" / "agy-tg" / "hosts.toml"
    try:
        cfg = Settings()
        return (hosts_file_override or cfg.hosts_file, cfg)
    except ValidationError:
        return (hosts_file_override or default_hf, None)


def _load_configs(hosts_file: Path, cfg: Settings | None) -> list[HostConfig]:
    if cfg is not None:
        return load_host_configs(cfg.model_copy(update={"hosts_file": hosts_file}))
    raw = read_hosts_table(hosts_file)
    out: list[HostConfig] = [
        HostConfig(
            host_id=LOCAL_HOST_ID,
            kind="local",
            label=str(raw.get(LOCAL_HOST_ID, {}).get("label") or LOCAL_HOST_ID),
            projects_root=str(Path.home() / "projects"),
            brain_root=str(Path.home() / ".gemini" / "antigravity-cli" / "brain"),
            scratch_dir=str(Path.home() / ".local" / "share" / "agy-tg" / "scratch-chat"),
            agy_bin=str(Path.home() / ".local" / "bin" / "agy"),
        )
    ]
    for hid, entry in raw.items():
        if hid == LOCAL_HOST_ID or not bool(entry.get("enabled", True)):
            continue
        out.append(
            HostConfig(
                host_id=hid,
                kind="ssh",
                label=str(entry.get("label") or hid),
                ssh_target=str(entry.get("ssh_target") or ""),
                identity_file=str(entry["identity_file"]) if entry.get("identity_file") else None,
                known_hosts=str(entry["known_hosts"]) if entry.get("known_hosts") else None,
                projects_root=str(entry.get("projects_root") or "~/projects"),
                brain_root=str(entry.get("brain_root") or "~/.gemini/antigravity-cli/brain"),
                scratch_dir=str(entry.get("scratch_dir") or "~/.local/share/agy-tg/scratch-chat"),
                agy_bin=str(entry.get("agy_bin") or "~/.local/bin/agy"),
                max_live_workers=int(entry.get("max_live_workers") or 2),
                connect_timeout_sec=int(entry.get("connect_timeout_sec") or 5),
                io_timeout_sec=int(entry.get("io_timeout_sec") or 15),
                enabled=True,
            )
        )
    return out


async def _pin_ssh_host_key(ssh_target: str, known_hosts: Path) -> tuple[bool, str]:
    host_part = ssh_target.rsplit("@", 1)[-1]
    if not host_part or ":" in host_part:
        return (False, "Use direct hostname/IP for --pin-host-key.")
    proc = await asyncio.create_subprocess_exec(
        "ssh-keyscan",
        "-H",
        "-T",
        "5",
        host_part,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(proc.communicate(), timeout=10.0)
    keys = out.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0 or not keys:
        return (False, err.decode("utf-8", errors="replace").strip()[:160] or "ssh-keyscan failed")
    known_hosts.parent.mkdir(parents=True, exist_ok=True)
    with known_hosts.open("a", encoding="utf-8") as fh:
        fh.write(keys + "\n")
    return (True, f"Pinned host key in {known_hosts}")


async def _reload_running_service(unit: str) -> tuple[bool, str]:
    proc = await asyncio.create_subprocess_exec(
        "systemctl",
        "--user",
        "reload",
        unit,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, err = await asyncio.wait_for(proc.communicate(), timeout=10.0)
    if proc.returncode == 0:
        return (True, f"Reloaded {unit}")
    return (False, err.decode("utf-8", errors="replace").strip()[:160] or f"exit {proc.returncode}")


async def run_host_cli(args: argparse.Namespace) -> int:
    """Dispatch `agy-tg host <subcommand>` and return process exit code."""
    hosts_file, cfg = _load_settings_or_default(getattr(args, "hosts_file", None))
    as_json = bool(getattr(args, "as_json", False))
    sub = args.host_cmd

    if sub == "list":
        cfgs = _load_configs(hosts_file, cfg)
        if as_json:
            payload = {"hosts_file": str(hosts_file), "hosts": [asdict(c) for c in cfgs]}
            sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        else:
            for c in cfgs:
                tgt = c.ssh_target or "local"
                sys.stdout.write(
                    f"- {c.host_id} ({c.display_label}) · {c.kind} · {tgt} · {c.projects_root}\n"
                )
        return 0

    if sub == "test":
        cfgs = _load_configs(hosts_file, cfg)
        selected = [c for c in cfgs if args.host_id is None or c.host_id == args.host_id]
        if not selected:
            sys.stderr.write(f"Host not found: {args.host_id}\n")
            return 1
        results: list[dict[str, Any]] = []
        all_ok = True
        for c in selected:
            tr = LocalTransport(c) if c.kind == "local" else SshTransport(c)
            h = await tr.check_health()
            all_ok = all_ok and h.online
            results.append({"host_id": c.host_id, "label": c.display_label, **asdict(h)})
        if as_json:
            sys.stdout.write(json.dumps({"ok": all_ok, "results": results}, indent=2) + "\n")
        else:
            for r in results:
                icon = "✅" if r["online"] else "❌"
                detail = r["agy_version"] or r["error"] or "ok"
                sys.stdout.write(f"{icon} {r['host_id']} ({r['label']}): {detail}\n")
        return 0 if all_ok else 1

    if sub == "add":
        if args.pin_host_key:
            kh = (
                Path(args.known_hosts).expanduser()
                if args.known_hosts
                else (Path.home() / ".ssh" / "known_hosts")
            )
            pinned, pmsg = await _pin_ssh_host_key(args.ssh, kh)
            if not pinned:
                sys.stderr.write(f"Host key pin failed: {pmsg}\n")
                return 1
        candidate = HostConfig(
            host_id=args.host_id,
            kind="ssh",
            label=args.label or args.host_id,
            ssh_target=args.ssh,
            identity_file=args.identity_file,
            known_hosts=args.known_hosts,
            projects_root=args.projects_root,
            agy_bin=args.agy_bin,
            max_live_workers=args.max_workers,
            enabled=True,
        )
        health_dict: dict[str, Any] | None = None
        if not args.no_probe:
            tr = SshTransport(candidate)
            health = await tr.check_health()
            health_dict = asdict(health)
            if not health.online:
                out_err = {"ok": False, "host_id": candidate.host_id, "health": health_dict}
                msg = json.dumps(out_err, indent=2) if as_json else f"Probe failed: {health.error}"
                sys.stderr.write(msg + "\n")
                return 1
            candidate = HostConfig(
                **{**asdict(candidate), "agy_bin": tr.resolved_agy_bin or candidate.agy_bin}
            )
        upsert_host_entry(hosts_file, candidate)
        reloaded, reload_msg = (False, "")
        if args.reload:
            unit = cfg.update_systemd_unit if cfg is not None else "agy-tg.service"
            reloaded, reload_msg = await _reload_running_service(unit)
        payload_add = {
            "ok": True,
            "hosts_file": str(hosts_file),
            "host": asdict(candidate),
            "health": health_dict,
            "reloaded": reloaded,
            "reload_detail": reload_msg,
        }
        msg_ok = (
            json.dumps(payload_add, indent=2)
            if as_json
            else f"Saved host '{candidate.host_id}' to {hosts_file} (0600)"
        )
        sys.stdout.write(msg_ok + "\n")
        return 0

    if sub == "remove":
        removed = remove_host_entry(hosts_file, args.host_id)
        if args.reload and removed:
            unit = cfg.update_systemd_unit if cfg is not None else "agy-tg.service"
            await _reload_running_service(unit)
        if as_json:
            sys.stdout.write(json.dumps({"ok": removed, "host_id": args.host_id}) + "\n")
        else:
            txt = (
                f"Removed '{args.host_id}' from {hosts_file}"
                if removed
                else f"Host '{args.host_id}' not found."
            )
            sys.stdout.write(txt + "\n")
        return 0 if removed else 1

    if sub == "tunnel-config":
        sys.stdout.write(
            render_tunnel_config(
                args.host_id, primary_ssh=args.primary, port=args.port, platform=args.platform
            )
        )
        return 0
    return 1
