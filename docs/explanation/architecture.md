---
title: Architecture & Security Model
description: Modular design, two-process isolation, worker eviction, and threat model of agy-tg.
---

# Architecture & Security Model

## System Layers

```mermaid
flowchart LR
    TG["Telegram Bot API (long-polling)"] --> Kit["agy_tg.tg_kit (httpx[socks])"]
    Kit --> Ctrl["BridgeController (handlers.py)"]
    Ctrl --> Auth["AuthManager (fail-closed RBAC)"]
    Ctrl --> I18N["i18n (TOML EN/RU)"]
    Ctrl --> Store["SQLite WAL (SessionStore + UserStore)"]
    Ctrl --> Sched["SlotScheduler (max 2 workers)"]
    Sched --> Admin["admin_acp (Owner)"]
    Sched --> Guest["agy-guest-ctl + bwrap + guest_acp"]
```

## Key Design Decisions

1. **Embedded `tg_kit`:** Zero private external dependencies. All Telegram API networking, token redaction, callback encoding, and bot profile syncing live inside `src/agy_tg/tg_kit/`.
2. **Three-Tier Worker Pool (`worker_pool.py`):** Because `agy acp --process-per-session` caps live workers, `WorkerPool` evicts immediately on topic switch, enforces an LRU cap while protecting active turns, and reaps idle workers on a periodic GC loop without touching SQLite history.
3. **Owner Priority & FIFO Guests (`slot_scheduler.py`):** The owner is always guaranteed at least 1 live worker slot (up to 2 when guests are idle). Guests share 1 FIFO-serialized slot and shut down to `0 MB` RAM after `guest_idle_shutdown_sec`.
4. **Shared-Account Quota Overlap Guard (`quota_guard.py`):** When owner and guest share a Google account, concurrent owner turns are tracked so owner quota deltas are never charged against a guest's personal allowance.
5. **Defense in Depth for Guests:**
   - Separate Linux UID (`agy-guest`) + strict `settings.json` (`0600`)
   - Wildcard-free `sudoers` allowing only 6 fixed `agy-guest-ctl` subcommands + scoped `AGY_GUEST_UID`
   - Bubblewrap (`bwrap`) per-UID mount namespace hiding `/home/*` and all other guests' directories
   - Bidirectional ACP `session/request_permission` (`GuestPermissionGuard`) validating every tool call and path
