---
title: macOS & Windows (WSL2) Desktops
description: Run agy-tg natively on macOS (launchd) or Windows WSL2, or attach your laptop as a remote SSH execution host.
---

# macOS & Windows (WSL2) Desktops

`agy-tg` supports **macOS** and **Windows (WSL2)** both as standalone owner bridges and as remote SSH execution backends attached to an always-on Linux primary server.

> **Multi-user guest isolation note:** Bubblewrap (`bwrap`) guest sandboxing is Linux-only (`AGY_TG_GUEST_ENABLED=false` on macOS). Owner workspaces, quotas, voice STT, self-update, and multi-host SSH work natively on macOS and WSL2.

## macOS (LaunchAgent / `launchd`)

### 1. Install & Configure

```bash
git clone https://github.com/FornaxProject/agy-tg.git
cd agy-tg
uv sync
uv run agy-tg init            # prompts hidden for bot token, auto-detects Homebrew agy & timezone
uv run agy-tg doctor          # checks LaunchAgent status & local agy
```

### 2. Install & Start LaunchAgent

```bash
uv run agy-tg setup-service --install   # writes ~/Library/LaunchAgents/io.fornaxproject.agy-tg.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/io.fornaxproject.agy-tg.plist
tail -n 40 ~/Library/Logs/agy-tg.out.log
```

Self-updates triggered from Telegram (`/access → 🔄 Updates`) automatically restart the LaunchAgent via `launchctl kickstart -k`.

### 3. Attach a macOS Laptop to a Primary Linux Server

Enable **System Settings → General → Sharing → Remote Login (SSH)** on macOS, then generate a persistent `launchd` reverse tunnel:

```bash
uv run agy-tg host tunnel-config macbook --primary my-bridge-server --port 2223 --platform macos
```

`agy-tg` automatically prefixes remote SSH commands with `/opt/homebrew/bin` and `~/.local/bin`, so Homebrew-installed `agy` and `python3` work over non-interactive SSH without modifying shell rc files.

---

## Windows (WSL2)

### 1. Enable `systemd` in WSL2

Inside your Ubuntu WSL2 distro, ensure `/etc/wsl.conf` contains:

```ini
[boot]
systemd=true
```

Restart WSL from Windows PowerShell (`wsl --shutdown`) and reopen your distro.

### 2. Keep WSL2 Alive After Closing Terminal Windows

`loginctl enable-linger` keeps user services alive inside WSL2, but Windows stops an idle WSL2 VM ~8 seconds after the last terminal closes. Register a lightweight login task in Windows PowerShell (no admin rights required):

```powershell
schtasks /Create /TN "WSL-agy-tg-keepalive" /SC ONLOGON /RL LIMITED /TR "wsl.exe -d Ubuntu --exec sleep infinity"
```

### 3. Run Standalone or Attach as a Remote Host

- **Standalone bridge inside WSL2:** run `uv run agy-tg init` → `uv run agy-tg setup-service --install` → `systemctl --user enable --now agy-tg.service`.
- **Remote backend for an always-on Linux server:** install `openssh-server` in WSL2 (listening on `127.0.0.1:22`) and generate both the reverse tunnel unit and Windows keep-alive command:

```bash
uv run agy-tg host tunnel-config laptop-wsl --primary my-bridge-server --port 2222 --platform wsl
```

Then register the host on the primary server without restarting the bot:

```bash
uv run agy-tg host add laptop-wsl --ssh laptop-wsl --label "Laptop WSL" --reload
```
