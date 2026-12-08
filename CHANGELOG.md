# Changelog

All notable changes to **`FornaxProject/agy-tg`** are documented in this file.

## [Unreleased]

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
