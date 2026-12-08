---
title: Quick Start & Systemd
description: Install and run agy-tg on Linux in two minutes with zero-config owner claim.
---

# Quick Start & Systemd

## Prerequisites

- Linux host (`x86_64` or `aarch64` / ARM64) with **Python 3.13+** and [`uv`](https://docs.astral.sh/uv/)
- Authenticated Google Antigravity CLI (`~/.local/bin/agy`)
- Telegram Bot API token from `@BotFather`

## 1. Clone and Install

```bash
git clone https://github.com/FornaxProject/agy-tg.git
cd agy-tg
uv sync                 # core install (~130 MB RAM idle)
# uv sync --extra voice # optional: faster-whisper local voice STT
```

## 2. Configure Environment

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

## 3. First Run & Owner Claim

```bash
uv run agy-tg
```

Look for the one-time link in stdout:

```text
[agy-tg] FIRST-RUN OWNER CLAIM (TTL 10m): https://t.me/<your_bot>?start=claim_<token>
```

Open it in Telegram to register as the owner and unlock the full admin interface.

## 4. Enable `systemd --user` Service

```bash
install -d ~/.config/systemd/user
sed "s|%h/agy-tg|$PWD|g" deploy/systemd/agy-tg.service > ~/.config/systemd/user/agy-tg.service
systemctl --user daemon-reload
systemctl --user enable --now agy-tg.service
journalctl --user -u agy-tg.service -f
```
