---
title: Configuration & Environment
description: Complete reference for AGY_TG_* environment variables loaded from ~/.config/agy-tg/env.
---

# Configuration & Environment

All settings use the `AGY_TG_` prefix and are loaded from `~/.config/agy-tg/env` (`0600`) or process environment variables.

## Core Settings

| Variable | Default | Description |
| --- | --- | --- |
| `AGY_TG_BOT_TOKEN` | *(required)* | Telegram Bot API token from `@BotFather` |
| `AGY_TG_OWNER_ID` | unset | Numeric owner Telegram ID; leave unset on first run for `/start claim_<token>` |
| `AGY_TG_LOCALE` | `en` | Default UI & agent prompt language (`en` or `ru`); overridable per user in Telegram |
| `AGY_TG_TIMEZONE` | `UTC` | IANA timezone for quota reset formatting (e.g. `UTC`, `Europe/Moscow`, `America/New_York`) |
| `AGY_TG_PROJECTS_ROOT` | `~/projects` | Root directory scanned dynamically for repositories and 1-level project groups |
| `AGY_TG_AGY_BIN` | `which agy` / `~/.local/bin/agy` | Path to the owner's `agy` CLI binary (auto-detected from `PATH` when available) |
| `AGY_TG_DEFAULT_MODEL` | `gemini-4-neon` | Default model for owner sessions |
| `AGY_TG_DEFAULT_EFFORT` | `high` | Default reasoning effort (`low`, `medium`, `high`, `xhigh`, `max`) |
| `AGY_TG_SYNC_BOT_PROFILE` | `true` | Sync bundled bot name, description, and avatar on startup (`false` keeps custom `@BotFather` metadata) |
| `AGY_TG_PROXY` | unset | Optional HTTP or SOCKS5 proxy URL for Telegram Bot API |

## Worker Pool & Quotas

| Variable | Default | Description |
| --- | --- | --- |
| `AGY_TG_MAX_LIVE_WORKERS` | `2` | Maximum concurrent live ACP workers for owner |
| `AGY_TG_MAX_TOTAL_WORKERS` | `2` | Combined live worker budget across owner and guest pools |
| `AGY_TG_WORKER_IDLE_TTL_SEC` | `1800` | Evict idle ACP workers after this many seconds |
| `AGY_TG_OWNER_TURN_TIMEOUT_SEC` | `3600` | Hard per-turn timeout for owner prompts in seconds (`0` = unlimited) |
| `AGY_TG_QUOTA_WARN_PCT` | `15` | Background alert threshold for remaining account quota |

## Multi-User Guest Contour

| Variable | Default | Description |
| --- | --- | --- |
| `AGY_TG_GUEST_ENABLED` | `false` | Enable isolated `agy-guest` contour (requires `install-guest.sh`) |
| `AGY_TG_GUEST_ALLOW_SANDBOX_SHELL` | `false` | Global default for sandboxed Python/Vision shell (overridable live per guest in Admin UI) |
| `AGY_TG_GUEST_DEFAULT_MODEL` | `gemini-4-carbon` | Default model enforced for guests |
| `AGY_TG_GUEST_DEFAULT_EFFORT` | `low` | Default reasoning effort enforced for guests |
| `AGY_TG_GUEST_DEFAULT_LIMIT_5H_PCT` | `10.0` | Default 5-hour quota share cap per guest (`0` = unlimited) |
| `AGY_TG_GUEST_DEFAULT_LIMIT_WEEKLY_PCT` | `10.0` | Default weekly quota share cap per guest (`0` = unlimited) |
| `AGY_TG_GUEST_TURN_TIMEOUT_SEC` | `240` | Hard per-turn timeout for guest prompts |
| `AGY_TG_GUEST_IDLE_SHUTDOWN_SEC` | `1200` | Stop idle `guest_acp` subprocess back to `0 MB` RAM |

## Local Voice STT

| Variable | Default | Description |
| --- | --- | --- |
| `AGY_TG_VOICE_ENABLED` | `true` | Enable voice/audio transcription when `[voice]` extra is installed |
| `AGY_TG_VOICE_MODEL` | `small` | `faster-whisper` model (`tiny`, `base`, `small`, `medium`) |
| `AGY_TG_VOICE_LANGUAGE` | unset | Optional forced ISO-639-1 language code; auto-detected when omitted |
| `AGY_TG_VOICE_IDLE_UNLOAD_SEC` | `600` | Unload Whisper model from RAM after idle timeout |
| `AGY_TG_VOICE_MAX_BYTES` | `20971520` | Maximum inbound audio size in bytes (20 MB) |

## Multi-Host Execution Backends

Owner-only remote SSH backends are optional (`local` is always active). See [Multi-Host Execution Backends](/how-to/multi-host) and `config/hosts.toml.example`.

| Variable | Default | Description |
| --- | --- | --- |
| `AGY_TG_HOSTS_FILE` | `~/.config/agy-tg/hosts.toml` | Path to optional TOML multi-host registry (mode `0600`) |
| `AGY_TG_HOSTS_JSON` | unset | Optional inline JSON host map (overrides `hosts.toml`) |
| `AGY_TG_HOST_HEALTH_INTERVAL_SEC` | `60` | Background SSH host health check interval in seconds (`0` disables) |

## Self-Update & Release Notifications

Owner-only background GitHub Release checker (ETag + rate-limit backoff) and transactional in-bot / CLI self-update with online SQLite backup, offline `doctor` preflight, automatic rollback, and `systemd` restart.

| Variable | Default | Description |
| --- | --- | --- |
| `AGY_TG_UPDATE_CHECK_ENABLED` | `true` | Enable background GitHub Release notifications to the owner |
| `AGY_TG_UPDATE_CHECK_INTERVAL_SEC` | `3600` | Check interval in seconds (1 hour, ETag-cached; `0` disables background loop) |
| `AGY_TG_UPDATE_REPO` | `FornaxProject/agy-tg` | GitHub `owner/repo` queried for `/releases/latest` |
| `AGY_TG_UPDATE_SYSTEMD_UNIT` | `agy-tg.service` | User systemd unit restarted via `systemctl --user restart --no-block` |
| `AGY_TG_UPDATE_ALLOW_SELF_APPLY` | `true` | Allow applying verified Git tag upgrades from the Telegram Admin UI |

## CLI Subcommands

| Command | Purpose |
| --- | --- |
| `uv run agy-tg` (or `run`) | Start the Telegram bridge polling loop |
| `uv run agy-tg init [--non-interactive]` | Guided first-run wizard creating `~/.config/agy-tg/env` (`0600`) and running `doctor` |
| `uv run agy-tg doctor [--json] [--offline]` | Run non-interactive preflight checks for env, Telegram API, guest sandbox, and SSH hosts |
| `uv run agy-tg setup-service [--platform auto\|systemd\|launchd] [--install]` | Render or install the OS user service (`systemd --user` on Linux/WSL, `launchd` LaunchAgent on macOS) |
| `uv run agy-tg setup-systemd [--dir PATH] [--install]` | Render or install `~/.config/systemd/user/agy-tg.service` (with `ExecReload` `SIGHUP` support) |
| `uv run agy-tg host {list\|test\|add\|remove\|tunnel-config}` | Manage remote SSH hosts in `hosts.toml` (`0600`), probe health, hot-reload (`--reload`), and generate reverse tunnel configs |
| `uv run agy-tg update --check [--json]` | Check GitHub Releases for a newer stable tag (ETag-cached) |
| `uv run agy-tg update --apply [--tag vX.Y.Z] [--restart] [--json]` | Back up `state.db`, fast-forward Git checkout, `uv sync`, verify `doctor --offline` (auto-rollback on error), and optionally restart `systemd` |
| `uv run agy-tg --version` | Print installed `agy-tg` version (with `git describe --tags` fallback) |
