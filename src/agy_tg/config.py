"""Typed runtime settings loaded from environment or ~/.config/agy-tg/env."""

from __future__ import annotations

import shutil
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def default_agy_bin() -> str:
    """Resolve `agy` from PATH when available, falling back to ~/.local/bin/agy."""
    if (found := shutil.which("agy")) is not None:
        return found
    return str(Path.home() / ".local" / "bin" / "agy")


class Settings(BaseSettings):
    """Configuration for the agy-tg Telegram bridge."""

    model_config = SettingsConfigDict(
        env_prefix="AGY_TG_",
        env_file=str(Path.home() / ".config" / "agy-tg" / "env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    bot_token: SecretStr
    owner_id: int | None = None
    projects_root: Path = Field(default_factory=lambda: Path.home() / "projects")
    db_path: Path = Field(
        default_factory=lambda: Path.home() / ".local" / "share" / "agy-tg" / "state.db"
    )
    scratch_dir: Path = Field(
        default_factory=lambda: Path.home() / ".local" / "share" / "agy-tg" / "scratch-chat"
    )
    brain_root: Path = Field(
        default_factory=lambda: Path.home() / ".gemini" / "antigravity-cli" / "brain"
    )
    agy_bin: str = Field(default_factory=default_agy_bin)
    default_model: str = "gemini-4-neon"
    default_effort: str = "high"
    quota_warn_pct: int = 15
    quota_check_interval_sec: int = 900
    status_edit_interval_sec: float = 2.0
    max_live_workers: int = 2
    worker_idle_ttl_sec: int = 1800
    worker_gc_interval_sec: int = 300
    owner_turn_timeout_sec: int = 3600
    guest_enabled: bool = False
    guest_allow_sandbox_shell: bool = False
    guest_linux_user: str = "agy-guest"
    guest_agy_bin: str = "/usr/local/libexec/agy-guest/agy"
    guest_data_root: Path = Field(default_factory=lambda: Path("/var/lib/agy-guest"))
    shared_quota_account: bool = False
    guest_default_model: str = "gemini-4-carbon"
    guest_default_effort: str = "low"
    guest_default_limit_5h_pct: float = 10.0
    guest_default_limit_weekly_pct: float = 10.0
    guest_turn_timeout_sec: int = 240
    guest_idle_shutdown_sec: int = 1200
    max_total_workers: int = 2
    locale: str = "en"
    timezone: str = "UTC"
    voice_enabled: bool = True
    voice_model: str = "small"
    voice_language: str | None = None
    voice_idle_unload_sec: int = 600
    voice_max_bytes: int = 20 * 1024 * 1024
    hosts_file: Path = Field(
        default_factory=lambda: Path.home() / ".config" / "agy-tg" / "hosts.toml"
    )
    hosts_json: str | None = None
    host_health_interval_sec: int = 60
    update_check_enabled: bool = True
    update_check_interval_sec: int = 3600
    update_repo: str = "FornaxProject/agy-tg"
    update_systemd_unit: str = "agy-tg.service"
    update_allow_self_apply: bool = True
    sync_bot_profile: bool = True
    proxy: str | None = None
