# ADR-0004: Industrial Multi-Host Lifecycle & Cross-Platform Parity (macOS / WSL2)

- **Status:** Implemented
- **Date:** 2026-12-20
- **Target:** `agy-tg` `v1.5.0`

## Context

`ADR-0002` delivered a hardened multi-host runtime (`HostRegistry`, `SshTransport`, Zero-Trust `remote_fs_script.py`, parallel turns, independent quotas), and `ADR-0003` added industrial self-update and guided `agy-tg init`. However, two major operational friction points remained for external OSS adopters:

1. **Multi-host lifecycle friction:** adding a remote machine required manually editing `~/.ssh/config`, `~/.ssh/known_hosts`, `~/.config/agy-tg/hosts.toml`, and a reverse-tunnel service; changing `hosts.toml` forced a full service restart (interrupting active turns); remote Google OAuth expiration could not be refreshed from Telegram; and non-interactive SSH calls failed on macOS Homebrew nodes lacking `/opt/homebrew/bin` in `PATH`.
2. **Linux-only service management:** `setup-systemd`, `doctor.py` (`loginctl enable-linger`), and `updater_apply.py` (`systemctl --user restart`) assumed Linux `systemd`, creating false warnings on macOS desktops and non-systemd WSL2 environments.

## Decision

### 1. Remote SSH PATH & In-Bot Remote OAuth

- Prefix all remote SSH commands (`acp`, `python3`, `usage`, `models`, `acp --login`) in `ssh_argv.py` / `ssh_transport.py` with `REMOTE_PATH_PREFIX` (`~/.local/bin`, `~/.local/share/mise/shims`, `/opt/homebrew/bin`, `/usr/local/bin`) and allow `health` in `remote_fs_script.py` to fall back to `shutil.which("agy")`.
- Add `oauth_status` and `oauth_logout` to `remote_fs_script.py` (checking non-empty token existence without reading secrets) and `oauth_login_command()` to `SshTransport`.
- Extend `OAuthLoginManager.start_login(..., custom_cmd=...)`, `oauth_handlers.py`, `admin_ui.py`, and `admin_callbacks.py` to support `host:<host_id>` profiles inside `/access → OAuth`, and route proactive `admin:<host_id>` auth alerts directly to `k:hlogin:<host_id>`.

### 2. Zero-Downtime `hosts.toml` Hot-Reload & `/host` UX

- Add `HostRegistry.reload_from_settings(settings, active_turn_hosts)` returning `ReloadReport(added, updated, removed, deferred, error)`:
  - Fail-closed on malformed TOML (live registry stays untouched).
  - Active-turn protection: hosts with running turns are deferred rather than killed.
  - Newly added/updated hosts are health-probed immediately.
- Trigger hot-reload from Telegram (`/host → ♻️ Reload hosts`) and via POSIX `SIGHUP` (`ExecReload=/bin/kill -HUP $MAINPID` in `systemd` unit).
- Add one-tap `💬 Just chat` next to `📁 Projects` on `/host` and reset stale SSH `AcpClient` subprocesses when refreshing previously offline hosts.

### 3. Declarative Host Management CLI (`agy-tg host`)

- Add `host_toml.py` (zero-dependency atomic `0600` writer) and `host_cli.py`:
  - `agy-tg host list [--json]`
  - `agy-tg host test [host_id] [--json]`
  - `agy-tg host add <id> --ssh <target> [--pin-host-key] [--reload] [--json]` (probes SSH, auto-detects `agy_bin`, writes `0600` entry, optionally reloads the running daemon)
  - `agy-tg host remove <id> [--reload]`
  - `agy-tg host tunnel-config <id> --primary <alias> [--port N] [--platform linux|macos|wsl]`
- Intentionally keep SSH key/host-key provisioning in CLI rather than Telegram chat to uphold Zero-Trust boundaries.

### 4. Cross-Platform Service Layer (`service_mgr.py`)

- Centralize `detect_platform()` (`linux`, `wsl`, `macos`, `other`), `render_systemd_unit()` (with `ExecReload`), `render_launchd_plist()` (`~/Library/LaunchAgents/io.fornaxproject.agy-tg.plist`), `is_running_under_service_manager()` (`INVOCATION_ID` or `XPC_SERVICE_NAME`), and `service_restart_argv()` (`systemctl --user restart --no-block` vs `launchctl kickstart -k`).
- Expose `agy-tg setup-service [--platform auto|systemd|launchd] [--install]` while retaining `setup-systemd`.
- Make `doctor.py` OS-aware (`launchd_agent` on macOS, WSL non-systemd detection, clear Linux requirement when `guest_enabled=true` on macOS).

## Consequences

- Operators can onboard Linux servers, macOS desktops, and Windows/WSL2 workstations in minutes with zero manual TOML editing and zero bridge restarts.
- Remote OAuth expiration is recovered from Telegram in one tap with immediate secret-message deletion.
- Zero new third-party dependencies were added.
