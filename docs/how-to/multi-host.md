---
title: Multi-Host Execution Backends
description: Route owner sessions across local and remote SSH hosts with parallel background turns and independent quotas.
---

# Multi-Host Execution Backends

Single-host deployments need **zero** configuration — the implicit `local` host is always enabled.
Add `~/.config/agy-tg/hosts.toml` (`chmod 0600`) whenever you want one Telegram bot to control both an always-on primary Linux bridge host and one or more remote Linux/WSL2 workstations over SSH.

## Security & Scope Guarantees

- **Owner-only:** remote hosts are never exposed to guests (`agy-guest` stays strictly local inside Bubblewrap).
- **Zero-Trust SSH:** `agy-tg` invokes `ssh` directly with `BatchMode=yes`, `StrictHostKeyChecking=yes`, bounded timeouts, and no `shell=True`.
- **Safe remote IO:** project browsing, uploads, artifacts, and originals run through an audited JSON-over-stdin helper enforcing `O_NOFOLLOW`, root jails, and secret-file blocks (never `sshfs`).
- **True parallel turns & independent quotas:** each host owns its own `AcpClient`, `WorkerPool`, and Google AI quota buckets. Switching hosts in Telegram never cancels an in-flight turn on another host.

## 1. Prepare SSH Access

### Option A — Direct LAN / VPN SSH

On the **primary bridge host**, configure a non-interactive alias in `~/.ssh/config` and pre-pin the remote host key:

```ini
Host workstation
    HostName 192.0.2.50
    User alice
    IdentityFile ~/.ssh/id_ed25519_workstation
    IdentitiesOnly yes
```

```bash
ssh-keyscan -H 192.0.2.50 >> ~/.ssh/known_hosts
ssh -o BatchMode=yes workstation '~/.local/bin/agy --version'
```

### Option B — Reverse SSH Tunnel (NAT / Laptop / WSL2)

For laptops or WSL2 machines behind endpoint firewalls, keep an outbound tunnel from the **remote workstation** to the primary bridge host using [agy-tg-tunnel.service.example](https://github.com/FornaxProject/agy-tg/blob/main/deploy/systemd/agy-tg-tunnel.service.example):

```bash
# On the remote workstation (ensure local sshd listens on 127.0.0.1:22)
install -d ~/.config/systemd/user
cp deploy/systemd/agy-tg-tunnel.service.example ~/.config/systemd/user/agy-tg-tunnel.service
$EDITOR ~/.config/systemd/user/agy-tg-tunnel.service   # set <primary-bridge-host>
systemctl --user daemon-reload
systemctl --user enable --now agy-tg-tunnel.service
loginctl enable-linger "$USER"
```

Then on the **primary bridge host**, add a loopback alias in `~/.ssh/config` (`HostName 127.0.0.1`, `Port 2222`, `HostKeyAlias workstation`) and pin its host key in `~/.ssh/known_hosts`.

## 2. Register the Host with `agy-tg host` (Recommended)

You no longer need to edit `~/.config/agy-tg/hosts.toml` by hand or restart the bot:

```bash
# Optional: generate reverse tunnel service + ~/.ssh/config snippet for Linux, macOS, or WSL2
uv run agy-tg host tunnel-config workstation --primary my-bridge-server --port 2222 --platform linux

# Probe SSH, auto-detect remote agy_bin, write ~/.config/agy-tg/hosts.toml (0600), and hot-reload
uv run agy-tg host add workstation --ssh workstation --label "Workstation" --reload

# Inspect or verify configured hosts at any time
uv run agy-tg host list --json
uv run agy-tg host test --json
```

You can also hot-reload `hosts.toml` directly in Telegram via `/host → ♻️ Reload hosts` or via `systemctl --user reload agy-tg.service` (`SIGHUP`) — active turns on busy hosts are never interrupted.

To authorize or refresh Google OAuth on any remote host without SSHing in manually, open `/access → 🔐 OAuth` in Telegram (or tap the proactive re-auth alert if a remote token expires).

## 3. Manual `~/.config/agy-tg/hosts.toml` Reference

```bash
install -d -m 0700 ~/.config/agy-tg
cp config/hosts.toml.example ~/.config/agy-tg/hosts.toml
chmod 0600 ~/.config/agy-tg/hosts.toml
```

Enable your remote host entry (`enabled = true`):

```toml
[hosts.local]
label = "Main Server"

[hosts.workstation]
kind = "ssh"
label = "Workstation"
ssh_target = "workstation"
agy_bin = "~/.local/bin/agy"
projects_root = "~/projects"
brain_root = "~/.gemini/antigravity-cli/brain"
scratch_dir = "~/.local/share/agy-tg/scratch-chat"
max_live_workers = 2
connect_timeout_sec = 5
io_timeout_sec = 15
enabled = true
```

In Telegram, use `/host` (or the `🖥 Host` button in **📁 Projects**) to switch the execution host per chat/topic, start a new chat immediately, and inspect independent per-host quota tabs in **`📊 Quota`**. For macOS and Windows/WSL2 specifics, see [macOS & Windows (WSL2) Desktops](/how-to/desktop-macos-wsl).
