---
title: Roadmap
description: Delivery milestones for FornaxProject/agy-tg from initial Telegram UI to public OSS v1.0.
---

# Roadmap — `agy-tg`

## Phase 1 — Interactive UI & Core Hardening (`v0.1.0`)

- [x] Bot profile & avatar synced at startup
- [x] Persistent 2×2 Reply bar and editable in-place main menu
- [x] Paginated project, model, reasoning effort, and session pickers with close confirmation
- [x] Live quota view with traffic-light indicators, reset countdowns, and low-quota alerts
- [x] Resilient ACP subprocess lifecycle (`stderr` drain, `process_epoch` invalidation, SQLite `session_history`)
- [x] General chat mode, buffered unassigned prompt picker, and New Project incubator wizard

## Phase 2 — Media, Artifacts & Worker Reliability (`v0.2.x`)

- [x] Outbound/inbound file & photo delivery, `/artifacts` browser + plan approval cards, interactive `ask_question` buttons
- [x] Three-tier ACP worker eviction (`WorkerPool`: topic-switch, LRU cap, idle GC), visible callback error fallback, and structured JSON tracebacks

## Phase 3 — Multi-User Isolation, In-Bot Auth & Sandboxed Guest Tools (`v0.3.0`–`v0.5.0`)

- [x] ADR-0001, fail-closed RBAC (`claim_`/`inv_`/Knock 24h, DM-only guests), `user_id` anti-IDOR isolation, admin-enforced per-user model/effort & 5h/7d quota-share limits (`10%` default via `agy usage --json` float64)
- [x] Two-process `guest_acp` OS isolation (`agy-guest` user, `/usr/local/libexec/agy-guest-ctl`, wildcard-free `sudoers`, POSIX ACLs), bidirectional `session/request_permission` `GuestPermissionGuard`, and `SlotScheduler`
- [x] In-bot `agy acp --login` OAuth flow for Admin & Guest with immediate `deleteMessage`, log redaction, and proactive auth-error alerts
- [x] Scoped Telegram slash menus, history preservation on `/close`, and per-user live Admin UI toggle for sandboxed Python/Agentic Vision tools

## Phase 4 — Maintainability, Quota Precision & Daily UX (`v0.6.x`)

- [x] Decomposed `handlers.py` into thin coordinator + focused services (`session_service`, `guest_models`, `owner_runner`, `auth_flow`, `oauth_handlers`, `screen_builders`)
- [x] Automatic `/usr/local/bin/agy` sync (`agy-guest-ctl sync-bin` + `ExecStartPre`)
- [x] Shared-account quota overlap guard (`quota_guard.py`), combined guest summary in `/quota`, and private `My Limit` view for guests
- [x] Local voice STT (`faster-whisper` CPU `int8` with lazy load & idle RAM unloading)
- [x] Quick-command buttons (`/plan`, `/fix`, `/code-audit`) and optional per-topic pinned status card

## Phase 5 — Public GitHub OSS Graduation (`FornaxProject/agy-tg` `v1.0.0`)

- [x] Per-guest Linux mount-namespace isolation via Bubblewrap (`bwrap`) inside `agy-guest-ctl`
- [x] Embedded `tg_kit` (zero private dependencies), dynamic project groups, configurable timezone (`AGY_TG_TIMEZONE`), and `voice_model="small"` default
- [x] Full `en` / `ru` TOML `i18n` with per-user toggle (`🌐 EN / RU`) and CI parity test gate
- [x] `AGPL-3.0-only` license, adaptive SVG showcase (`banner-dark/light`, `ui-preview-en/ru`), bilingual `README.md` / `README.ru.md`, and VitePress documentation site (`en` + `ru`)
- [x] Export clean orphan history via `oss-pipeline` to `github.com/FornaxProject/agy-tg` + GitHub Actions supply-chain CI/release (`pip-audit`, Cosign, SBOM, SLSA) + `agy-tg-lab` companion

## Phase 6 — Multi-Host Execution Backends (`v1.2.0`, `ADR-0002`)

- [x] `HostTransport` / `LocalTransport` / `SshTransport` + `HostRegistry`, additive SQLite `host_id` + `chat_hosts` migration, and per-session parallel background turns across hosts (incl. same-DM host switch)
- [x] Zero-Trust JSON-over-stdin remote FS helper (`O_NOFOLLOW`, root jail, blocked secret names, bounded timeouts) for remote projects, uploads, artifacts, originals, and blank-project scaffolding
- [x] Owner-only `/host` switcher, host badges (menu, projects, sessions, pinned card, turn progress & footer), independent per-host `/quota` tabs & watchdog, and EN/RU `i18n` parity
- [x] Isolated server build & live two-host E2E verification (primary Linux host ↔ remote WSL2 workstation over reverse SSH tunnel) without touching production
- [x] Agent-First CLI (`agy-tg doctor --json`, `setup-systemd`, `--version`), `hosts.toml` & reverse SSH tunnel templates, EN/RU Multi-Host & Agent-First install guides, auto-attachment allowlist, and `ask_question` lifecycle fix (`v1.2.0`)

## Phase 7 — Media Hardening & Industrial Self-Update (`v1.3.0`–`v1.4.0`, `ADR-0003`)

- [x] Inbound photo normalization (`Pillow` + `pillow-heif`, EXIF, 40 MP cap, originals), Telegram album merging (`MediaGroupBuffer`), outbound preview compression, and configurable `AGY_TG_OWNER_TURN_TIMEOUT_SEC` (`v1.3.0`)
- [x] Runtime version resolver (`git describe --tags` fallback) and bundled `importlib.resources` bot profiles & avatar
- [x] Rate-limit-safe GitHub Release checker (`ETag`/`304`, backoff), proactive owner release notifications, and transactional self-update engine (active-turns guard, online SQLite backup, `[voice]` extra preservation, offline `doctor` preflight + auto-rollback, `systemctl --user restart --no-block`, post-boot verification)
- [x] Owner-only Telegram Admin UI (`/access` → `🔄 Updates`, two-step confirmation) and CLI `agy-tg update --check/--apply` with EN/RU `i18n` parity (`v1.4.0`)

## Phase 8 — Multi-Host Lifecycle & Cross-Platform Parity (`v1.5.0`, `ADR-0004`)

- [x] Declarative host management CLI (`agy-tg host list/test/add/remove/tunnel-config`), atomic `0600` `hosts.toml` writer, `--pin-host-key`, remote `agy` PATH auto-detection, and `--reload`
- [x] Zero-downtime `hosts.toml` hot-reload via Telegram (`/host → ♻️ Reload hosts`) and `SIGHUP` (`ExecReload`) with active-turn deferral and stale SSH reconnect on refresh
- [x] Remote per-host Google OAuth over SSH inside `/access → OAuth` (status, login, logout) and proactive re-auth alert routing for `admin:<host_id>`
- [x] Cross-platform service layer (`agy-tg setup-service` for Linux/WSL `systemd` + macOS `launchd` LaunchAgent, OS-aware `doctor`, `launchctl kickstart -k` self-update restart, and EN/RU macOS/WSL2 desktop guides)

## Phase 9 — Operational Polish & 1-Command OSS Distribution (`v1.6.0`, `ADR-0005`)

- [x] Unified owner-only `/status` dashboard (version, update status, uptime, RSS RAM, per-host latency/workers, guest sandbox, local voice STT)
- [x] Persistent SQLite `in_flight_turns` tracking and startup recovery marking orphaned progress cards after restarts or OOMs
- [x] SHA-256 verified wheel/package self-update (`updater_pkg.py`) supporting `uv tool install` and `uv pip` installs with `SHA256SUMS.txt` verification, online DB backup, and rollback
- [x] PyPI Trusted Publishing (OIDC) and Cosign-signed multi-stage OCI Docker image (`ghcr.io/fornaxproject/agy-tg`) in GitHub Actions
