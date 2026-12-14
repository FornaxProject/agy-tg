# Changelog

All notable changes to **`FornaxProject/agy-tg`** are documented in this file.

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
