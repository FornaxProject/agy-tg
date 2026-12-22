# Changelog

All notable changes to **`FornaxProject/agy-tg`** are documented in this file.

## [1.6.4] - 2026-12-22

### Security & Changed
- **Strict Invite-Only RBAC & Silent Drop (`auth.py`, `auth_flow.py`, `admin_ui.py`):** removed the unauthenticated Knock Flow (`register_knock`, access-request owner notifications, and stranger replies). Unsolicited DMs — including bare `/start` and invalid/expired tokens — are now completely dropped with zero Telegram API replies, zero SQLite writes, and zero owner push notifications. `try_redeem_invite()` and guest restore (`appr`) now fail closed when `AGY_TG_GUEST_ENABLED=false`.
- **Stealth Per-Role Slash Commands (`commands.py`, `app.py`, `bot_profile*.toml`):** removed global `default`-scope commands from bundled bot profiles and added `deleteMyCommands` on startup so unauthenticated users see an empty command menu. Guest slash commands are now scoped strictly per chat (`scope={"type": "chat", "chat_id": uid}`) on invite redemption, startup, and language switch, and cleared automatically on ban/revocation.

### Added
- **Active Invite Revocation & User Cleanup (`user_store.py`, `admin_ui.py`, `admin_callbacks.py`):** added an active-invites counter and one-tap **`🗑 Revoke invites`** button in `/access`, plus **`🗑 Delete record`** on banned and legacy pending user cards to clean up stale database rows.
- **`AGY_TG_SYNC_BOT_PROFILE` Setting (`config.py`, `app.py`):** optional boolean flag (default `true`) allowing owners to disable startup bot name/description/avatar syncing and keep a custom minimal profile configured in `@BotFather`.

## [1.6.3] - 2026-12-20

### Changed
- **Controller Modular Decomposition (`handlers.py` 872L → 375L):** extracted `message_pipeline.py` (168L, inbound updates/voice/media-groups/cancel), `controller_runtime.py` (210L, task lifecycle, idle reaping, host project cache, bounded dicts), `controller_facades.py` (131L, screen & quota delegates), and `controller_sessions.py` (175L, session/auth/prompt delegates) with 100% backwards-compatible `BridgeController` API and `mypy --strict` parity (119 files, 0 errors).

## [1.6.2] - 2026-12-20

### Added
- **Owner `/update` Command (`screen_router.py`):** direct owner-only shortcut to force-check GitHub Releases and open the in-bot update screen.
- **`python -m agy_tg` Entrypoint (`__main__.py`):** enables standard module invocation across packaged and virtual environments.
- **Polling Liveness Heartbeat (`polling.py`, `app.py`, `Dockerfile`):** refreshes `~/.local/share/agy-tg/heartbeat` on every successful Telegram `getUpdates` poll, powering a real liveness `HEALTHCHECK` (`mtime < 120s`) in the OCI container image.
- **CI Wheel & `uv tool install` Smoke Test (`.github/workflows/ci.yml`):** builds a real wheel on every push/PR, installs it into an isolated `uv tool` environment, and verifies `agy-tg --version`, `setup-service` (`systemd`/`launchd` direct-binary output), and `doctor --json --offline`.

### Fixed
- **PEP 508 Wheel & Rollback Specs (`updater_pkg.py`):** formatted local wheel installs as `agy-tg[voice] @ file://...` and version rollbacks as `agy-tg[voice]==X.Y.Z` (fixing invalid `agy-tg==X.Y.Z[voice]`), and switched post-install preflight to invoke the freshly installed `agy-tg` binary / `python -m agy_tg`.
- **Docker Compose Ergonomics (`deploy/docker/docker-compose.yml`, `Dockerfile`):** upgraded builder `uv` to `0.10.12`, allowed writing `hosts.toml` inside `~/.config/agy-tg`, and documented optional standalone ELF `agy` mounting vs remote-SSH-only containers.
- **Long-Uptime Memory & History Bounds (`handlers.py`, `store.py`):** bounded abandoned in-memory `drafts`, `pending_prompts`, and `active_questions` dicts (LRU cap 64) and added automatic `session_history` pruning (retaining the 500 newest entries per user plus all active `sessions`).

### Changed
- **Faster ETag-Cached Release Notifications (`config.py`):** lowered default `AGY_TG_UPDATE_CHECK_INTERVAL_SEC` from `21600` (6h) to `3600` (1h, conditional `304 Not Modified`).
- **GitHub Actions Node 24 Modernization (`.github/workflows/ci.yml`, `pages.yml`):** upgraded all workflow actions (`checkout@v7`, `setup-uv@v7`, `attest-build-provenance@v4`, `upload-artifact@v7`, `download-artifact@v8`, `docker/*`, `setup-node@v7`, `*-pages@v5`) and fixed `pages.yml` `workflow_run` trigger name to `"CI & Release"`.

## [1.6.1] - 2026-12-20

### Fixed
- **PyPI / `uv tool` User Service Generation (`service_mgr.py`, `cli.py`):** `agy-tg setup-service` and `agy-tg setup-systemd` now auto-detect packaged installs (`detect_install_kind() == "package"` without a local `pyproject.toml`) and render direct binary invocation (`ExecStart=<agy-tg> run` for `systemd` and `[<agy-tg>, "run"]` for macOS `launchd`) with `WorkingDirectory=$HOME`, instead of failing with `uv run --directory` outside a git checkout.

### Changed
- **Documentation & Badges Sync:** added live PyPI and GHCR badges to `README.md` / `README.ru.md` and updated `docs/{,ru/}index.md`, `docs/{,ru/}how-to/agent-install.md`, `docs/{,ru/}how-to/desktop-macos-wsl.md`, and `AGENTS.md` to showcase one-command `uv tool install agy-tg`, `agy-tg setup-service`, and `ghcr.io/fornaxproject/agy-tg`.

## [1.6.0] - 2026-12-20

### Added
- **Unified `/status` Dashboard (`ADR-0005`, `status_ui.py`):** owner-only runtime status screen showing installed version, update availability, process uptime, RSS RAM (`MB`), active turns, per-host online/latency/worker/version breakdown, guest sandbox state, and local `faster-whisper` status, with one-tap navigation to `/host`, `/quota`, and `Updates`.
- **In-Flight Turn Recovery (`store.py`, `turn_runner.py`, `app.py`):** additive SQLite `in_flight_turns` table persists active progress card IDs so any turn interrupted by an abrupt restart or OOM is automatically marked `⚠️ Turn interrupted by service restart` on startup instead of staying frozen.
- **SHA-256 Verified Package Self-Update (`updater_pkg.py`):** extends `agy-tg update --apply` and the Telegram Admin UI to `uv tool install` and `pip` package installations, verifying downloaded GitHub Release wheels against `SHA256SUMS.txt` in constant time (`hmac.compare_digest`) with online SQLite backup, offline `doctor` preflight, and rollback.
- **1-Command OSS Distribution (PyPI & GHCR):** added PyPI metadata and clean `[tool.hatch.build.targets.sdist]` allowlist in `pyproject.toml`, PyPI OIDC Trusted Publishing (`publish-pypi`) and Cosign-signed OCI Docker publishing (`publish-ghcr` → `ghcr.io/fornaxproject/agy-tg`) in `.github/workflows/ci.yml`, plus multi-stage non-root `Dockerfile`, `.dockerignore`, and `deploy/docker/docker-compose.yml`.

## [1.5.1] - 2026-12-20

### Fixed
- **Clean In-Bot Self-Update Restart & Polling Offset Ack:** deferred `systemctl --user restart --no-block` by `0.5s` via background task after sending the restarting notice, added a graceful `getUpdates(offset, poll_seconds=0)` ack on `run_polling` shutdown so Telegram never replays the last callback after restart, and treated `SIGTERM` exit codes (`-15`/`143`) from `systemctl` during cgroup teardown as a successful restart.

## [1.5.0] - 2026-12-20

### Added
- **Declarative Host Management CLI (`ADR-0004`):** added `agy-tg host {list,test,add,remove,tunnel-config}` (`host_cli.py`, `host_toml.py`) with SSH probing, remote `agy` binary auto-detection, optional `--pin-host-key` (`ssh-keyscan`), atomic `0600` `~/.config/agy-tg/hosts.toml` editing, `--reload` live activation, and reverse SSH tunnel generators for Linux (`systemd`), macOS (`launchd`), and Windows/WSL2 (including Windows Task Scheduler keep-alive).
- **Zero-Downtime `hosts.toml` Hot-Reload:** added `HostRegistry.reload_from_settings()` triggered from Telegram (`/host → ♻️ Reload hosts`) or `SIGHUP` (`systemctl --user reload agy-tg.service`), failing closed on invalid TOML and deferring hosts with active turns so in-flight work is never interrupted.
- **In-Bot Remote Google OAuth over SSH:** added `oauth_status` / `oauth_logout` in `remote_fs_script.py`, `SshTransport.oauth_login_command()`, and per-host login/logout controls inside `/access → OAuth`.
- **Cross-Platform Service Layer (`service_mgr.py`):** added `agy-tg setup-service` (auto-selecting `systemd --user` with `ExecReload` on Linux/WSL or `launchd` LaunchAgent on macOS), macOS `launchctl kickstart -k` restart support in `updater_apply.py`, OS-aware `agy-tg doctor` checks, and bilingual EN/RU guides for [macOS & Windows (WSL2)](docs/how-to/desktop-macos-wsl.md).

### Fixed
- **Proactive Remote OAuth Alerts:** fixed `render_auth_alert` and `notify_auth_error` for `admin:<host_id>` profiles so remote auth failures show the host's display name and link directly to remote SSH OAuth login instead of falling back to `Guest`.
- **Non-Interactive SSH PATH on macOS/Homebrew:** prefixed remote SSH commands (`acp`, `python3`, `usage`, `models`, `acp --login`) with common user/Homebrew/mise `PATH` directories so macOS Homebrew installs work out of the box.
- **`/host` Screen Flow & Reconnect:** added a one-tap `💬 Just chat` button next to `📁 Projects` on `/host` and reset stale SSH `AcpClient` processes when refreshing previously offline hosts.

## [1.4.0] - 2026-12-20

### Added
- **Industrial Self-Update & Release Notifications (`ADR-0003`):**
  - Rate-limit-safe GitHub Release checker (`updater_check.py`) using `If-None-Match` (`ETag` / `304`), `Retry-After` / `X-RateLimit-Reset` backoff, proxy support, draft/prerelease filtering, signed-asset detection (`SHA256SUMS.txt` + `.bundle`/`.whl`), and `0600` persisted `update_state.json`.
  - Background `_update_watchdog` notifying the owner once per newly published stable release with HTML-escaped release notes and one-tap upgrade navigation.
  - Transactional update engine (`updater_apply.py` + `updater_state.py`) with active-turns & voice-task guard, online SQLite backup (`0600`, 3-file rotation), strict SemVer tag & fast-forward validation, `[voice]` extra preservation during `uv sync --frozen`, offline `agy-tg doctor --json --offline` preflight with automatic `git reset --hard` rollback on failure, non-blocking `systemctl --user restart --no-block`, and post-boot version verification (`update_pending.json`).
  - Owner-only Telegram Admin UI (`updater_ui.py`, `updater_callbacks.py`, `CB_UPD`, two-step confirmation inside `/access → 🔄 Updates`) with full EN/RU `i18n` parity.
  - CLI subcommand `agy-tg update --check [--json]` and `agy-tg update --apply [--tag vX.Y.Z] [--restart] [--json]`.
  - Runtime settings `AGY_TG_UPDATE_CHECK_ENABLED`, `AGY_TG_UPDATE_CHECK_INTERVAL_SEC`, `AGY_TG_UPDATE_REPO`, `AGY_TG_UPDATE_SYSTEMD_UNIT`, and `AGY_TG_UPDATE_ALLOW_SELF_APPLY`.
- **Runtime Version Resolution (`version.py`):** resolves `__version__` from package metadata with automatic `git describe --tags --always` fallback for editable/source checkouts (eliminating `0.0.0` in `--version`, `doctor --json`, and ACP `clientInfo`).
- **Guided Onboarding Wizard (`agy-tg init`):** interactive and `--non-interactive` first-run setup (`init_wizard.py`) that collects the bot token securely (`getpass`), auto-detects host timezone and `agy` on `PATH`, writes `~/.config/agy-tg/env` (`0600`), and runs `agy-tg doctor`; `setup-systemd` now resolves the active `uv` binary path automatically.

### Changed
- **Bundled Package Data (`src/agy_tg/resources/`):** moved `bot_profile.toml`, `bot_profile.ru.toml`, and `agy-tg.jpg` into the Python package and switched profile sync in `app.py` to `importlib.resources` so wheel and editable installations behave identically.
- **Dynamic Project Groups & Root Projects:** removed hardcoded personal `PROJECT_GROUPS` (`home/infra/oss/dev/biz`) from the `/blank` wizard and reference picker; groups are now discovered dynamically from `projects_root` (with flat root-directory scaffolding supported on both local and SSH transports).
- **UX Polish & Guardrails:** surfaced explicit session-vs-next-host badges + a one-tap `🆕 Start chat on <host>` button in `/start` when switching hosts on an active session, guarded the `/access` invite button with an actionable alert when `AGY_TG_GUEST_ENABLED=false`, resolved `AGY_TG_AGY_BIN` via `shutil.which("agy")` fallback, and removed internal jargon from `/help`.

## [1.3.0] - 2026-12-20

### Added
- **Configurable Owner Turn Timeout:** added `AGY_TG_OWNER_TURN_TIMEOUT_SEC` (default `3600`, `0` = unlimited) propagated to both normal turns and mid-turn steering.
- **Inbound Photo Normalization & Originals (`Pillow` + `pillow-heif`):** EXIF auto-orientation, decompression-bomb cap (`40 MP`), smart `<= 2048px` Vision normalization preserving crisp PNG screenshots and `4:4:4` JPEG text clarity (including iPhone `HEIC/HEIF`, `BMP`, `TIFF`), plus saving every incoming photo original to disk so editing/crop/image-generator tools can access untouched files.
- **Telegram Album Merging (`MediaGroupBuffer`):** coalesces `media_group_id` photo/document albums into a single ACP turn for both owner and guests instead of triggering steering spam or guest busy rejections.
- **Outbound Photo Preview Safety:** compresses oversized (> 10 MB or `w + h > 10000`) generated images for Telegram `sendPhoto` previews while keeping full originals up to 20 MB behind the Originals button, and falls back to `sendDocument` for ultra-tall strips (> 20:1).

### Fixed
- **Timeout Diagnostics & Cleanup:** explicitly handled `TimeoutError` in `run_agent_turn` with `acp.cancel()` and localized timeout notices (including duration), and added `type(exc).__name__` fallback so exceptions with empty `str(exc)` never render blank `Agent error` cards.
- **Attachment Scan Warnings & Polling Timeouts:** checked `is_auto_attachable_ref` ahead of `is_safe_path` in local delivery to eliminate false `attachment_blocked_or_missing` warnings on repository docs, and split `TelegramClient` `httpx.Timeout` (`connect=10s, read=45s, write=15s, pool=10s`) to reduce spurious `getUpdates` `ReadTimeout` noise.

## [1.2.0] - 2026-12-14

### Added
- **Multi-Host Execution Backends (`ADR-0002`):** owner-only `HostRegistry` (`LocalTransport` + `SshTransport`) configured via `~/.config/agy-tg/hosts.toml` (`0600`) or `AGY_TG_HOSTS_JSON`, additive SQLite `host_id` + `chat_hosts` migration, and concurrent background turns across hosts (including same-DM host switching).
- **Zero-Trust Remote IO:** bounded-timeout SSH transport (`BatchMode=yes`, `StrictHostKeyChecking=yes`, reverse SSH tunnel friendly) and JSON-over-stdin remote FS helper (`O_NOFOLLOW`, root jail, secret-name denylist) for remote projects, uploads, artifacts, originals, and blank-project scaffolding.
- **Multi-Host Telegram UX & Independent Quotas:** `/host [name]` command, owner-only `CB_HOST` switcher, compact host badges across menu/projects/sessions/pinned cards/turn footers, independent per-host `/quota` tabs & watchdog, and EN/RU `i18n` parity.
- **Agent-First CLI & Onboarding:** `agy-tg doctor [--json] [--offline]` non-interactive preflight diagnostics, `agy-tg setup-systemd [--install]` unit generator, `agy-tg --version`, `config/hosts.toml.example`, `deploy/systemd/agy-tg-tunnel.service.example`, and bilingual EN/RU guides for Multi-Host and Agent-First installation.

### Fixed
- **Auto-Attachment Allowlist:** stopped auto-uploading referenced repository source files, CI/config files, and project Markdown docs in `project`/`blank` modes across both local and SSH transports while keeping `UserFacing` artifacts, images, PDFs, and archives automatic.
- **`ask_question` Lifecycle & Reply Truncation:** tracked active questionnaires by `toolCallId` (ignoring stale `tool_call_update` completion events from the previous turn), preserved response text emitted before `ask_question`, delivered artifacts created alongside questionnaires, and stopped clearing `current_chunks` on UI meta-tools (`update_focus`, `update_steps`).
- **Hermetic Test Isolation:** isolated `Settings` `env_file` and `AGY_TG_*` variables in `tests/conftest.py` so `pytest` stays deterministic on hosts with live `~/.config/agy-tg/env`.

## [1.1.0] - 2026-12-09

### Security
- Rejected symlinks, path traversal, and non-regular files in artifact discovery/delivery (`O_NOFOLLOW`, `is_safe_path`, `session_id` validation, `512 KB` view cap, `settings.json`/`state.db` denylist).
- Moved `structlog.processors.format_exc_info` ahead of token redactors, added URL-encoded Google OAuth code redaction (`4%2F0...`), removed bot-token URL exposure from Telegram file download errors, and hid raw internal exceptions from guest users.
- Eliminated TOCTOU in `agy-guest-ctl sync-bin` by reading the owner binary as `$OWNER_USER` into a root-owned temp file and relocating the guest binary to private `/usr/local/libexec/agy-guest/agy` (`0750 root:agy-guest`).
- Hardened guest isolation: fail-closed Bubblewrap (`exit 78` if missing) with `--unshare-pid --unshare-ipc --new-session`, read-only `settings.json` (`0440 root:agy-guest` + `--ro-bind`), SSRF URL validation for `fetch`, expanded `_PATH_KEYS`, case-insensitive `BypassSandbox`, and `0700`/`0600` permissions + exact-only session owner lookups on `state.db`.

### Added
- Explicit `AGY_TG_SHARED_QUOTA_ACCOUNT` flag (default `false`) governing `QuotaOverlapGuard` and `AGY_TG_GUEST_AGY_BIN` for tracking the private guest CLI binary.
- Comprehensive security and reliability regression test suites (`test_security_hardening.py`, `test_reliability_audit.py`, `test_acp_scheduler_audit.py`).

### Fixed
- Parsed Telegram JSON `description` on HTTP 4xx responses in `tg_kit/client.py`, restoring `edit_message_safe` `"message is not modified"` suppression and stale `pinned_status` cleanup.
- Fixed fail-open guest quota checks, false `1.0 - after` billing on failed pre-turn quota fetches, and zeroed guest summaries in owner `/quota` when using separate Google accounts.
- Fixed `SlotScheduler` self-eviction of a guest's warm worker, synchronized `guest_acp` control calls under `_guest_lock`/`_budget_lock`, made `AcpClient.close_session()` a no-op when stopped, incremented `process_epoch` in `stop()`, cleaned up subprocesses on `initialize`/`_read_loop` failure, and propagated `locale` to `AcpClient.new_session()`.
- Offloaded local Whisper voice STT to background tasks so polling never stalls, fixed `/cancel` for queued guest turns, added OAuth subprocess TTL cleanup, resilient `_quota_watchdog`, instant `SIGTERM` polling cancellation, and clean graceful shutdown before `store.close()`.
- Fixed RBAC invite/owner-rotation edge cases, callback & project-group validation, Markdown CRLF/overlapping formatting, HTML escaping in knock cards, and `en`/`ru` help command parity.

## [1.0.0] - 2026-12-09

### Added
- Embedded `agy_tg.tg_kit` Telegram Bot API client (zero private external dependencies).
- Full `en` / `ru` TOML-backed `i18n` (`AGY_TG_LOCALE`, per-user `🌐 EN / RU` live toggle, localized agent prompts, and CI parity gate `test_i18n_parity`).
- Configurable display timezone (`AGY_TG_TIMEZONE`, default `UTC`) and dynamic project group discovery under `AGY_TG_PROJECTS_ROOT`.
- Local speech-to-text for Telegram voice/audio messages via optional `faster-whisper` (`[voice]` extra, `small` CPU `int8` default, lazy load + idle RAM unload, pinned `av<19`).
- Per-guest Linux mount-namespace isolation via Bubblewrap (`bwrap`) inside `/usr/local/libexec/agy-guest-ctl` with automatic namespace switching in `SlotScheduler`.
- Idempotent guest contour provisioner (`deploy/guest/install-guest.sh`), automatic `/usr/local/bin/agy` binary synchronization (`sync-bin` + `ExecStartPre`), and `.env.example`.
- Shared-account quota overlap guard (`quota_guard.py`), combined guest usage summary for `/quota`, and private `My Limit` quota screen for guests.
- Quick-command buttons (`/plan`, `/fix`, `/code-audit`) and optional per-topic pinned status card (`pinned_status.py`).
- Adaptive dark/light SVG showcase, bilingual `README.md` / `README.ru.md`, and VitePress documentation site (`en` + `ru`).
- Licensed under **GNU AGPL-3.0-only**.
