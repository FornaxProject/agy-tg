---
title: Quick Start & Systemd
description: Install and run agy-tg on Linux in two minutes with zero-config owner claim.
---

# Quick Start & Systemd

## Prerequisites

- Linux host (`x86_64` or `aarch64` / ARM64) with **Python 3.13+** and [`uv`](https://docs.astral.sh/uv/)
- Authenticated Google Antigravity CLI (`~/.local/bin/agy`)
- Telegram Bot API token from `@BotFather`

## 1. Install `agy-tg`

### Option A — 1-Command Install from PyPI (`uv tool`)

```bash
uv tool install agy-tg                 # core (~130 MB RAM idle)
# uv tool install 'agy-tg[voice]'      # optional: faster-whisper local voice STT
```

### Option B — From Source (`git clone`)

```bash
git clone https://github.com/FornaxProject/agy-tg.git
cd agy-tg
uv sync                 # core install (~130 MB RAM idle)
# uv sync --extra voice # optional: faster-whisper local voice STT
```

### Option C — Signed Docker Image (`ghcr.io/fornaxproject/agy-tg`)

See `deploy/docker/docker-compose.yml` (owner bridge + remote SSH hosts; note that Bubblewrap guest isolation requires a native Linux host).

## 2. Configure Environment (`agy-tg init`)

Run the guided wizard (prompts hidden for the bot token, writes `~/.config/agy-tg/env` with mode `0600`, auto-detects timezone and `agy` on `PATH`, and runs `doctor`):

```bash
uv run agy-tg init
```

Or create `~/.config/agy-tg/env` manually from `.env.example`:

```bash
install -d -m 0700 ~/.config/agy-tg
cp .env.example ~/.config/agy-tg/env
chmod 0600 ~/.config/agy-tg/env
```

Edit `~/.config/agy-tg/env` and set at least:

```ini
AGY_TG_BOT_TOKEN=your-botfather-token
AGY_TG_LOCALE=en
AGY_TG_TIMEZONE=UTC
```

Leave `AGY_TG_OWNER_ID` unset on first run to use the automatic 10-minute claim link.

## 3. Preflight Check (`agy-tg doctor`)

Validate environment permissions, local `agy`, Telegram API connectivity, and any configured SSH hosts before starting the polling loop:

```bash
uv run agy-tg doctor
# Machine-readable JSON output for scripts & AI agents:
# uv run agy-tg doctor --json
```

## 4. Enable `systemd --user` Service & Claim Ownership

Generate and install `~/.config/systemd/user/agy-tg.service` automatically for your current checkout, enable linger so the service survives SSH logout, and read the 10-minute claim link:

```bash
uv run agy-tg setup-systemd --install
systemctl --user daemon-reload
systemctl --user enable --now agy-tg.service
loginctl enable-linger "$USER"
journalctl --user -u agy-tg.service -n 40 --no-pager
```

Look for the one-time link in the startup log (or run `uv run agy-tg` in foreground first):

```text
[agy-tg] FIRST-RUN OWNER CLAIM (TTL 10m): https://t.me/<your_bot>?start=claim_<token>
```

Open it in Telegram to register as the owner and unlock the full admin interface.

> **Using an AI coding agent to install?** Point your agent to [Agent-First Installation Runbook](/how-to/agent-install). Want to control a remote workstation over SSH too? See [Multi-Host Execution Backends](/how-to/multi-host).
