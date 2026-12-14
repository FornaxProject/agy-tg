---
title: Agent-First Installation Runbook
description: Deterministic, non-interactive installation and verification procedure for AI coding agents deploying agy-tg on behalf of a user.
---

# Agent-First Installation Runbook

This page is a deterministic runbook for AI coding agents (Antigravity, Claude Code, Codex, Cursor, etc.) asked to install or configure **`agy-tg`** on a Linux host.

## Human-Only Boundaries (Stop & Ask)

An AI agent can automate everything **except** two user actions:
1. **Telegram Bot Token:** ask the user for `AGY_TG_BOT_TOKEN` from `@BotFather` (or let them paste it directly into `~/.config/agy-tg/env`). **Never** echo, print, or commit the token.
2. **Owner Claim Tap:** once `agy-tg.service` starts for the first time with `AGY_TG_OWNER_ID` unset, give the user the one-time `FIRST-RUN OWNER CLAIM` Telegram link so they can tap **Start**.

## Step 1 — Clone & Sync Dependencies

```bash
git clone https://github.com/FornaxProject/agy-tg.git ~/agy-tg
cd ~/agy-tg
uv sync                 # core (~130 MB idle RAM)
# Optional: if the user requested voice transcription (requires >= 2 GB RAM for base, >= 4 GB for small)
# uv sync --extra voice
```

Verify the CLI installed cleanly:

```bash
uv run agy-tg --version
```

## Step 2 — Prepare `~/.config/agy-tg/env` (`0600`)

```bash
install -d -m 0700 ~/.config/agy-tg
cp .env.example ~/.config/agy-tg/env
chmod 0600 ~/.config/agy-tg/env
```

Set at minimum:
- `AGY_TG_BOT_TOKEN=<token provided by user>`
- `AGY_TG_LOCALE=en` (or `ru`)
- `AGY_TG_TIMEZONE=<user IANA timezone, e.g. UTC or Europe/Moscow>`
- Leave `AGY_TG_OWNER_ID` unset on first run for zero-config claim.

## Step 3 — Optional Multi-Host (`hosts.toml`)

Only if the user requested a remote SSH workstation/server:
1. Ensure a passwordless key + SSH alias exists in `~/.ssh/config` and pin the remote host key in `~/.ssh/known_hosts` (never disable `StrictHostKeyChecking`).
2. Copy `config/hosts.toml.example` to `~/.config/agy-tg/hosts.toml` (`chmod 0600`) and enable the host entry.

## Step 4 — Preflight Gate (`agy-tg doctor --json`)

Run the non-interactive diagnostic gate **before** starting the daemon:

```bash
uv run agy-tg doctor --json
```

Inspect the JSON output:
- `"ok": true` → safe to start the service.
- Any check with `"status": "fail"` → follow its `"hint"` field and re-run `uv run agy-tg doctor --json` until `"ok": true`.
- Warnings (`"status": "warn"`) such as `systemd_linger` should be resolved before finishing.

## Step 5 — Install `systemd --user` Service & Extract Claim Link

```bash
uv run agy-tg setup-systemd --install
systemctl --user daemon-reload
systemctl --user enable --now agy-tg.service
loginctl enable-linger "$USER"
```

Read the startup log (never hang on `-f` without a timeout) and hand the claim link to the user:

```bash
sleep 2
journalctl --user -u agy-tg.service -n 40 --no-pager | grep "FIRST-RUN OWNER CLAIM" || true
```

## Done Checklist

- [ ] `uv run agy-tg doctor --json` returns `"ok": true`
- [ ] `systemctl --user is-active agy-tg.service` returns `active`
- [ ] `~/.config/agy-tg/env` (and `hosts.toml` if present) are mode `0600`
- [ ] User tapped the `FIRST-RUN OWNER CLAIM` link (or `AGY_TG_OWNER_ID` was pre-configured)
