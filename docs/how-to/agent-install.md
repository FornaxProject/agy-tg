---
title: Agent-First Installation Runbook
description: Deterministic, non-interactive installation and verification procedure for AI coding agents deploying agy-tg on behalf of a user.
---

# Agent-First Installation Runbook

This page is a deterministic runbook for AI coding agents (Antigravity, Claude Code, Codex, Cursor, etc.) asked to install or configure **`agy-tg`** on a Linux, WSL2, or macOS host.

## Human-Only Boundaries (Stop & Ask)

An AI agent can automate everything **except** two user actions:
1. **Telegram Bot Token:** ask the user for `AGY_TG_BOT_TOKEN` from `@BotFather` (or let them paste it directly into `~/.config/agy-tg/env`). **Never** echo, print, or commit the token.
2. **Owner Claim Tap:** once `agy-tg.service` starts for the first time with `AGY_TG_OWNER_ID` unset, give the user the one-time `FIRST-RUN OWNER CLAIM` Telegram link so they can tap **Start**.

## Step 1 — Install CLI (`uv tool` from PyPI, or Git Checkout)

**Recommended (PyPI package — zero clone required):**

```bash
uv tool install agy-tg               # core (~130 MB idle RAM)
# Optional: if the user requested voice transcription (requires >= 2 GB RAM for base, >= 4 GB for small)
# uv tool install 'agy-tg[voice]'
agy-tg --version
```

*(Alternative — source checkout for local development: `git clone https://github.com/FornaxProject/agy-tg.git ~/agy-tg && cd ~/agy-tg && uv sync`, then prefix commands below with `uv run`.)*

## Step 2 — Prepare `~/.config/agy-tg/env` (`0600`)

Run the non-interactive initializer (writes `0600` file atomically) or create `~/.config/agy-tg/env` directly:

```bash
agy-tg init --non-interactive --locale en --timezone UTC --projects-root ~/projects --skip-doctor
# Or write ~/.config/agy-tg/env (chmod 0600) with AGY_TG_BOT_TOKEN provided by the user.
```

Set at minimum:
- `AGY_TG_BOT_TOKEN=<token provided by user>`
- `AGY_TG_LOCALE=en` (or `ru`)
- `AGY_TG_TIMEZONE=<user IANA timezone, e.g. UTC or Europe/Moscow>`
- Leave `AGY_TG_OWNER_ID` unset on first run for zero-config claim.

## Step 3 — Optional Multi-Host (`hosts.toml`)

Only if the user requested a remote SSH workstation/server:

```bash
agy-tg host add workstation --ssh workstation --pin-host-key --reload
```

This probes `agy --version`, pins the host key into `~/.ssh/known_hosts` (never disables `StrictHostKeyChecking`), writes `~/.config/agy-tg/hosts.toml` (`0600`), and hot-reloads a running service.

## Step 4 — Preflight Gate (`agy-tg doctor --json`)

Run the non-interactive diagnostic gate **before** starting the daemon:

```bash
agy-tg doctor --json
```

Inspect the JSON output:
- `"ok": true` → safe to start the service.
- Any check with `"status": "fail"` → follow its `"hint"` field and re-run `agy-tg doctor --json` until `"ok": true`.
- Warnings (`"status": "warn"`) such as `systemd_linger` should be resolved before finishing.

## Step 5 — Install User Service (`systemd` / `launchd`) & Extract Claim Link

```bash
agy-tg setup-service --install
```

Then follow the OS-specific enable snippet printed by `setup-service`:

- **Linux / WSL2 (`systemd --user`):**
  ```bash
  systemctl --user daemon-reload
  systemctl --user enable --now agy-tg.service
  loginctl enable-linger "$USER"
  sleep 2
  journalctl --user -u agy-tg.service -n 40 --no-pager | grep "FIRST-RUN OWNER CLAIM" || true
  ```
- **macOS (`launchd` LaunchAgent):**
  ```bash
  launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/io.fornaxproject.agy-tg.plist
  sleep 2
  grep "FIRST-RUN OWNER CLAIM" ~/Library/Logs/agy-tg.out.log ~/Library/Logs/agy-tg.err.log 2>/dev/null || true
  ```

## Done Checklist

- [ ] `agy-tg doctor --json` returns `"ok": true`
- [ ] Service is active (`systemctl --user is-active agy-tg.service` or `launchctl list io.fornaxproject.agy-tg`)
- [ ] `~/.config/agy-tg/env` (and `hosts.toml` if present) are mode `0600`
- [ ] User tapped the `FIRST-RUN OWNER CLAIM` link (or `AGY_TG_OWNER_ID` was pre-configured)
