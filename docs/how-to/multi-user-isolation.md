---
title: Multi-User Bubblewrap Isolation
description: Provision the unprivileged agy-guest Linux contour with per-guest Bubblewrap mount namespaces.
---

# Multi-User Bubblewrap Isolation

`agy-tg` separates owner and guest execution into two distinct OS processes so guests can never read host repositories, SSH keys, or other guests' workspaces.

## 1. Provision the Guest Contour

Run the idempotent installer as `root`:

```bash
sudo apt-get install -y acl bubblewrap
# Optional: Python data-science packages if enabling guest sandbox shell
# sudo apt-get install -y python3-pil python3-matplotlib python3-openpyxl python3-scipy
sudo bash deploy/guest/install-guest.sh "$USER"
```

What `install-guest.sh` sets up:
- System user `agy-guest` (`/var/lib/agy-guest`, `/usr/sbin/nologin`)
- Hardened `settings.json` (`0600 agy-guest:agy-guest`, `allowNonWorkspaceAccess: false`, `toolPermission: "ask"`)
- Least-privilege POSIX ACLs on `users/` (`rwx`) and `brain/` (`rX`), keeping `antigravity-oauth-token` (`0600`) unreadable to the bot user
- Root-owned allowlisted wrapper `/usr/local/libexec/agy-guest-ctl` (`0755 root:root`)
- Wildcard-free `/etc/sudoers.d/agy-guest` (`0440`) validated with `visudo -cf`
- Synced `/usr/local/bin/agy` binary (`sync-bin`)

## 2. Enable in Configuration

Add to `~/.config/agy-tg/env`:

```ini
AGY_TG_GUEST_ENABLED=true
AGY_TG_GUEST_ALLOW_SANDBOX_SHELL=false
```

Restart the service (`systemctl --user restart agy-tg.service`), then open **`🔐 Access → 🔑 OAuth → Guest`** in Telegram to complete the in-bot Google OAuth login.

## 3. Per-Guest Mount Namespace (`bwrap`)

When `bwrap` is installed, `agy-guest-ctl acp` launches `agy` inside a read-only root mount namespace:
- `--ro-bind / /`
- `--tmpfs /home` (hides host user home directories)
- `--tmpfs /var/lib/agy-guest/users` + `--bind /var/lib/agy-guest/users/$AGY_GUEST_UID ...` (exposes only the active guest's workspace)

`SlotScheduler` automatically recycles `guest_acp` when switching between different guest UIDs, while keeping it warm for consecutive turns by the same guest.

## 4. Per-User Sandboxed Shell Toggle

In **`🔐 Access → Users → <Guest>`**, the administrator can toggle **Sandboxed Python/Vision Shell** live per guest. Even when enabled, `GuestPermissionGuard` enforces `BypassSandbox != true`, blocks secret/LAN/host paths, and restricts file access to the guest's workspace and current session's `brain/<session_id>/`.

## 5. Invite-Only Access & Silent Drop

Guest onboarding is strictly **invite-only**:
- Generate a single-use SHA-256 hashed link (`TTL 24h`) in **`🔐 Access → ➕ Create invite`** (available only when `AGY_TG_GUEST_ENABLED=true`). Unused links can be invalidated at any time via **`🗑 Revoke invites`**.
- Unsolicited messages and bare `/start` requests from unknown Telegram users are **silently dropped** — zero replies, zero database entries, and zero owner notifications.
- Slash commands are cleared from the public `default` Telegram scope and assigned per-chat only to the owner and authorized guests (and removed automatically on revocation). Set `AGY_TG_SYNC_BOT_PROFILE=false` if you also want to keep a custom minimal profile configured in `@BotFather`.
