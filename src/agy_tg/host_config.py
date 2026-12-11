"""TOML/JSON host configuration loader for multi-host execution backends."""

from __future__ import annotations

import json
import os
import tomllib
from typing import Any

import structlog

from agy_tg.config import Settings
from agy_tg.host_types import LOCAL_HOST_ID, HostConfig, HostKind

log = structlog.get_logger(__name__)


def default_local_config(settings: Settings, overrides: dict[str, Any] | None = None) -> HostConfig:
    """Build local HostConfig from Settings with optional hosts.toml overrides."""
    ov = overrides or {}
    return HostConfig(
        host_id=LOCAL_HOST_ID,
        kind="local",
        label=str(ov.get("label") or LOCAL_HOST_ID),
        projects_root=str(ov.get("projects_root") or settings.projects_root),
        brain_root=str(ov.get("brain_root") or settings.brain_root),
        scratch_dir=str(ov.get("scratch_dir") or settings.scratch_dir),
        agy_bin=str(ov.get("agy_bin") or settings.agy_bin),
        max_live_workers=int(ov.get("max_live_workers") or settings.max_live_workers),
        enabled=True,
    )


def _parse_host_entry(host_id: str, raw: dict[str, Any], settings: Settings) -> HostConfig:
    kind_raw = str(raw.get("kind") or ("local" if host_id == LOCAL_HOST_ID else "ssh")).lower()
    if kind_raw not in ("local", "ssh"):
        raise ValueError(f"Unsupported host kind for {host_id}: {kind_raw!r}")
    kind: HostKind = "local" if kind_raw == "local" else "ssh"
    if host_id == LOCAL_HOST_ID and kind == "local":
        return default_local_config(settings, raw)
    return HostConfig(
        host_id=host_id,
        kind=kind,
        label=str(raw.get("label") or host_id),
        ssh_target=str(raw.get("ssh_target") or ""),
        identity_file=str(raw["identity_file"]) if raw.get("identity_file") else None,
        known_hosts=str(raw["known_hosts"]) if raw.get("known_hosts") else None,
        projects_root=str(raw.get("projects_root") or "~/projects"),
        brain_root=str(raw.get("brain_root") or "~/.gemini/antigravity-cli/brain"),
        scratch_dir=str(raw.get("scratch_dir") or "~/.local/share/agy-tg/scratch-chat"),
        agy_bin=str(raw.get("agy_bin") or "~/.local/bin/agy"),
        max_live_workers=int(raw.get("max_live_workers") or settings.max_live_workers),
        connect_timeout_sec=int(raw.get("connect_timeout_sec") or 5),
        io_timeout_sec=int(raw.get("io_timeout_sec") or 15),
        enabled=bool(raw.get("enabled", True)),
    )


def load_host_configs(settings: Settings) -> list[HostConfig]:
    """Load host definitions from settings.hosts_json or settings.hosts_file with implicit local."""
    raw_map: dict[str, Any] = {}
    if settings.hosts_json:
        parsed = json.loads(settings.hosts_json)
        if not isinstance(parsed, dict):
            raise ValueError("AGY_TG_HOSTS_JSON must decode to a JSON object")
        raw_map = parsed.get("hosts", parsed) if isinstance(parsed.get("hosts"), dict) else parsed
    elif settings.hosts_file.is_file():
        try:
            mode = os.stat(settings.hosts_file).st_mode & 0o777
            if mode & 0o077:
                log.warning(
                    "hosts_file_permissive_mode",
                    path=str(settings.hosts_file),
                    mode=oct(mode),
                )
        except OSError:
            pass
        data = tomllib.loads(settings.hosts_file.read_text("utf-8"))
        hosts_tbl = data.get("hosts")
        if isinstance(hosts_tbl, dict):
            raw_map = hosts_tbl

    configs: list[HostConfig] = []
    local_raw = raw_map.get(LOCAL_HOST_ID)
    configs.append(
        default_local_config(settings, local_raw if isinstance(local_raw, dict) else None)
    )
    for host_id, entry in raw_map.items():
        if host_id == LOCAL_HOST_ID or not isinstance(entry, dict):
            continue
        cfg = _parse_host_entry(str(host_id), entry, settings)
        if cfg.enabled:
            configs.append(cfg)
    return configs
