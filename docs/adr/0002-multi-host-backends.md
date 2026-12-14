# ADR-0002: Multi-Host Execution Backends with Parallel Background Turns

- **Status:** Implemented (on dev branch `feat/multi-host-backends`, live-verified across primary Linux host + remote WSL2 workstation)
- **Date:** 2026-12-11
- **Target:** `agy-tg` `v1.2.0` (post-`v1.1.0`)

## Context

`agy-tg` `v1.1.x` binds the owner bridge (`BridgeController`) to a single local `AcpClient`, a single `WorkerPool`, and direct local filesystem access (`projects_root`, `brain_root`, `scratch_dir`, `agy usage --json`).

Owners frequently run a primary always-on Linux server (24/7 bridge host) alongside a secondary workstation or specialized environment (for example, a WSL2/Linux workstation with platform-specific SDKs, GPUs, or local test VMs). Running two independent Telegram bots works without code changes, but fragments navigation across chats/groups and duplicates bot configuration.

The goal is to let a single `agy-tg` instance route owner sessions across **multiple execution hosts** (`local` + one or more configured remote hosts) with live switching in Telegram while **keeping active turns running concurrently in the background** on the non-selected host.

## Architecture Assessment of Current Codebase

A code audit of `v1.1.0` shows a clean split between what is already transport-agnostic and what is host-coupled:

- **Ready for remote execution:**
  - `AcpClient` (`acp_client.py`) already accepts an arbitrary `command: tuple[str, ...]` and communicates strictly over JSON-RPC 2.0 `stdin`/`stdout`.
  - `BridgeController._active_turns[(chat_id, thread_id)]` already tracks turns as independent `asyncio.Task` objects per topic, so concurrent background execution across hosts fits the existing concurrency model.
- **Currently coupled to local filesystem (must be abstracted):**
  1. Workspace discovery & validation: `discover_projects(projects_root)` (`commands.py`), `Path.is_dir()` checks (`handlers.py`, `screen_router.py`).
  2. Artifact discovery & delivery: `discover_artifacts(brain_root, session_id)` (`artifacts.py`), attachment path resolution (`attachments.py`), outbound image reads (`turn_delivery.py`).
  3. Inbound uploads: writing Telegram photos/documents to `brain_root / session_id / .user_uploaded` (`turn_runner.py`, `owner_runner.py`).
  4. Runtime health & quota: `is_binary_stale()` via `/proc/<pid>/exe` (`acp_client.py`), `agy usage --json` (`quota.py`), and OAuth login (`oauth_flow.py`).
  5. Persistence: `sessions` and `session_history` (`store.py`) lack a `host_id` column, and `BridgeController` owns a single `self.acp` / `self.worker_pool`.

## Decision

### 1. `HostBackend` & `HostTransport` Abstraction

Introduce a typed `HostBackend` registry managed by `BridgeController` (owner-only; guests remain strictly local on the primary host under Bubblewrap):

- Each configured host (`host_id`: e.g. `local`, `workstation`) owns:
  - Its own `AcpClient` instance and independent `WorkerPool` (with per-host `max_live_workers` budget, so switching hosts never evicts or blocks an active turn on the other host).
  - A `HostTransport` implementation (`LocalTransport` vs `SshTransport`) providing five minimal async operations:
    1. `spawn_acp_command() -> tuple[str, ...]`
    2. `list_projects() -> list[str]` and `resolve_cwd(rel_or_abs: str) -> str`
    3. `upload_file(session_id: str, filename: str, data: bytes) -> str` (returns remote path)
    4. `list_artifacts(session_id: str) -> list[ArtifactInfo]` and `read_file(remote_path: str, max_bytes: int) -> bytes`
    5. `check_health() -> HostHealth` and optional `read_quota() -> QuotaSnapshot`
- **Avoid `sshfs`:** FUSE mounts over LAN/VPN hang VFS syscalls when a laptop sleeps or loses Wi-Fi, risking stalling the entire `asyncio` event loop. All remote FS operations must use bounded-timeout subprocess calls (`ssh` / SFTP / a lightweight stdio helper) with explicit cancellation.

### 2. Parallel Background Execution & Switching Semantics

- Add `host_id TEXT NOT NULL DEFAULT 'local'` to `sessions` and `session_history` in SQLite (`store.py`, idempotent schema migration).
- Each Telegram Forum Topic (or DM session) is bound to one `(host_id, session_id)`.
- **Parallelism:** Active turns are keyed by `(chat_id, thread_id)`. Starting a turn on Topic A (`local`) and switching to Topic B (`workstation`) — or switching the active host in DM while a previous turn finishes — keeps both `asyncio.Task` turns running concurrently on their respective `HostBackend` instances.
- **Topic host switch:** Changing the default host for a chat/topic applies to the next session (or creates a new session bound to the target host); an already running turn on the previous host finishes uninterrupted and posts its result tagged with its host badge.

### 3. Remote Transport Resilience & Lifecycle

- Remote `agy acp` is invoked over non-interactive SSH (`ssh -T -o BatchMode=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o ConnectTimeout=5 <ssh-alias> ...`).
- **Preferred workstation topology — Reverse SSH Tunnel:** For laptops and WSL2 hosts behind endpoint firewalls (Windows Defender / Hyper-V / AV firewalls), VPNs, or dynamic DHCP leases, the remote workstation maintains an outbound `systemd --user` reverse tunnel (`ssh -NT -o ExitOnForwardFailure=yes -R 127.0.0.1:<port>:127.0.0.1:<port> <primary-host>`) to the primary bridge host's loopback. From `agy-tg`'s perspective it is a standard SSH alias (`HostName 127.0.0.1`, pinned host key), requiring zero inbound firewall ports on the workstation. Live probe verified JSON-RPC `initialize` (`protocolVersion: 1`) and `agy usage --json` over this path.
- **Disconnect isolation:** If a remote host sleeps, reboots, or drops off the network:
  - Only turns bound to that `host_id` fail cleanly with a scrubbed offline error; the `local` backend and all other hosts remain completely unaffected.
  - Background health checks mark the remote host `offline` (shown in UI pickers) and lazily reconnect on the next user request once reachable.
- **Optional phase-2 durability:** Wrap remote `agy acp` behind a lightweight persistent remote supervisor (or Unix-socket daemon over SSH stdio forward) if surviving transient Wi-Fi drops mid-turn is required.

### 4. Configuration & Telegram UX

- Configured via a dedicated TOML file (`~/.config/agy-tg/hosts.toml`, mode `0600`) or env JSON, keeping `local` as the implicit default so single-host deployments require zero config changes.
- **UI additions (EN + RU `i18n` parity):**
  - Host selector button (`🖥 Host`) in the project picker and `/host [name]` command.
  - Compact host badge in pinned topic status cards, turn progress headers, and `/status` (showing online/offline state and active workers per host).
  - Project discovery cache refreshed per host on demand (with offline fallback to last-known list marked unavailable).

### 5. Security & Quota Invariants (Zero-Trust)

- **Owner-only boundary:** Remote hosts are never exposed to `guest` users; `GuestRunner` and `SlotScheduler` remain strictly bound to local `agy-guest` + Bubblewrap.
- **No `shell=True`, no secret leakage:** SSH argv lists are built strictly as tuples with `BatchMode=yes`, `IdentitiesOnly=yes`, explicit `IdentityFile`, and pre-verified `known_hosts` (never `StrictHostKeyChecking=no`). Remote paths are validated against the host's configured `projects_root` / `brain_root` before reading.
- **Independent per-host quotas:** Each execution host authenticates with its own Google AI account and quota buckets. `/quota` displays host switcher tabs in multi-host mode, `_quota_watchdog` monitors every online host independently (keyed by `(host_id, group, window, reset_iso)`), and `QuotaOverlapGuard` tracks only `local` owner turns because guests are strictly local.

## Implementation Plan (Vertical Stages)

| Stage | Scope | Key Files |
| --- | --- | --- |
| **Stage 1 — Core Abstraction & DB** | `HostConfig`, `HostTransport`, `LocalTransport`, `HostRegistry`, SQLite `host_id` + `chat_hosts` migration, per-session active turn tracking | `host_types.py`, `host_config.py`, `local_transport.py`, `host_registry.py`, `store.py`, `config.py`, `handlers.py`, `session_service.py` |
| **Stage 2 — `SshTransport` & Remote IO** | Bounded-timeout SSH ACP spawn (`check_binary_stale=False`), Zero-Trust JSON-over-stdin remote FS helper (`O_NOFOLLOW`, root jail, secret blocks), remote uploads/artifacts/originals, offline isolation | `ssh_argv.py`, `ssh_transport.py`, `remote_fs_script.py`, `artifacts.py`, `attachments.py`, `turn_delivery.py`, `turn_runner.py`, `owner_runner.py` |
| **Stage 3 — Telegram UX, Per-Host Quotas & i18n** | `/host` command, `CB_HOST` owner-only callbacks, host badges, per-host `/quota` tabs & watchdog, EN/RU locale parity, live two-host E2E verification | `ui_hosts.py`, `host_callbacks.py`, `ui_menus.py`, `ui_pickers.py`, `screen_builders.py`, `pinned_status.py`, `callbacks.py`, `screen_router.py`, `locales/{en,ru}.toml` |

## Operational Considerations (Workstation / Laptop Hosts)

When a remote backend runs on a laptop or WSL2 workstation rather than a server:

- Disable OS sleep/Modern Standby on AC power and guard against unattended OS update reboots (WSL2 does not auto-start before user login).
- Keep WSL2 alive with a persistent `systemd` service or lingering daemon to avoid `vmIdleTimeout` shutdowns.
- Use mirrored networking or a static LAN/VPN reservation with an explicit SSH daemon bound only to the private interface.
- Keep `local` as the primary always-on host so remote workstation downtime degrades gracefully without interrupting the Telegram bridge.

## Consequences

- **Positive:** Single Telegram bot and unified Forum Topics workflow across multiple machines; true parallel background execution; zero impact on single-host users; strict Zero-Trust separation from guest isolation.
- **Trade-offs:** Adds ~2 new modules (`host_backend.py`, `ssh_transport.py`) and refactors local `Path` calls in 6 existing modules; raw SSH `stdio` drops terminate an in-flight remote turn unless Phase-2 supervisor durability is added later.
