"""Atomic, zero-dependency TOML reader/writer for ~/.config/agy-tg/hosts.toml (mode 0600)."""

from __future__ import annotations

import contextlib
import json
import os
import tomllib
from pathlib import Path
from typing import Any

from agy_tg.host_types import LOCAL_HOST_ID, HostConfig, is_valid_host_id


def read_hosts_table(path: Path) -> dict[str, dict[str, Any]]:
    """Load the `[hosts.*]` table from `path` (returns empty dict if missing)."""
    if not path.is_file():
        return {}
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    hosts = raw.get("hosts")
    if not isinstance(hosts, dict):
        return {}
    return {str(k): dict(v) for k, v in hosts.items() if isinstance(v, dict)}


def _toml_val(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    return json.dumps(str(val), ensure_ascii=False)


def _format_entry(host_id: str, entry: dict[str, Any]) -> list[str]:
    order = (
        "kind",
        "label",
        "ssh_target",
        "identity_file",
        "known_hosts",
        "agy_bin",
        "projects_root",
        "brain_root",
        "scratch_dir",
        "max_live_workers",
        "connect_timeout_sec",
        "io_timeout_sec",
        "enabled",
    )
    lines = [f"[hosts.{host_id}]"]
    seen: set[str] = set()
    for key in order:
        if key in entry and entry[key] is not None and entry[key] != "":
            lines.append(f"{key} = {_toml_val(entry[key])}")
            seen.add(key)
    for key in sorted(entry):
        if key not in seen and entry[key] is not None and entry[key] != "":
            lines.append(f"{key} = {_toml_val(entry[key])}")
    return lines


def write_hosts_table(path: Path, hosts: dict[str, dict[str, Any]]) -> Path:
    """Atomically write `[hosts.*]` table with directory 0700 and file mode 0600."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path.parent, 0o700)
    header = [
        "# agy-tg multi-host execution registry (managed via `agy-tg host`, mode 0600)",
        "",
    ]
    blocks: list[str] = []
    ordered_ids = sorted(hosts, key=lambda k: (0 if k == LOCAL_HOST_ID else 1, k))
    for hid in ordered_ids:
        blocks.append("\n".join(_format_entry(hid, hosts[hid])))
    content = "\n".join(header) + ("\n\n".join(blocks) + "\n" if blocks else "")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(content, encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(tmp, 0o600)
    tmp.replace(path)
    return path


def host_config_to_entry(cfg: HostConfig) -> dict[str, Any]:
    """Serialize a validated SSH HostConfig into a `hosts.toml` table entry."""
    entry: dict[str, Any] = {
        "kind": cfg.kind,
        "label": cfg.display_label,
        "ssh_target": cfg.ssh_target,
        "agy_bin": cfg.agy_bin or "~/.local/bin/agy",
        "projects_root": cfg.projects_root or "~/projects",
        "brain_root": cfg.brain_root or "~/.gemini/antigravity-cli/brain",
        "scratch_dir": cfg.scratch_dir or "~/.local/share/agy-tg/scratch-chat",
        "max_live_workers": cfg.max_live_workers,
        "connect_timeout_sec": cfg.connect_timeout_sec,
        "io_timeout_sec": cfg.io_timeout_sec,
        "enabled": cfg.enabled,
    }
    if cfg.identity_file:
        entry["identity_file"] = cfg.identity_file
    if cfg.known_hosts:
        entry["known_hosts"] = cfg.known_hosts
    return entry


def upsert_host_entry(path: Path, cfg: HostConfig) -> Path:
    """Insert or update `[hosts.<cfg.host_id>]` in `path` preserving all other hosts."""
    if cfg.host_id == LOCAL_HOST_ID or not is_valid_host_id(cfg.host_id):
        raise ValueError(f"Invalid remote host_id: {cfg.host_id!r}")
    table = read_hosts_table(path)
    table.setdefault(LOCAL_HOST_ID, {"label": "Main Server"})
    table[cfg.host_id] = host_config_to_entry(cfg)
    return write_hosts_table(path, table)


def remove_host_entry(path: Path, host_id: str) -> bool:
    """Remove `[hosts.<host_id>]` from `path`; returns False if absent."""
    if host_id == LOCAL_HOST_ID:
        raise ValueError("Cannot remove the built-in 'local' host")
    table = read_hosts_table(path)
    if host_id not in table:
        return False
    del table[host_id]
    write_hosts_table(path, table)
    return True
