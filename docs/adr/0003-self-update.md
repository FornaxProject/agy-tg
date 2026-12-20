# ADR-0003: Industrial Self-Update, Release Notifications, and Bundled Resources

- **Status:** Implemented
- **Date:** 2026-12-20
- **Target:** `agy-tg` `v1.4.0`

## Context

`agy-tg` runs as a 24/7 user-level `systemd` daemon (`agy-tg.service`) installed from a Git checkout with `uv sync` (optionally `--extra voice`) or as a built Python wheel. Previously:

1. Editable/source checkouts reported `"0.0.0"` in `agy-tg --version`, `agy-tg doctor --json`, and ACP `clientInfo` because `pyproject.toml` keeps `version = "0.0.0"` until CI stamps release wheels.
2. Bot identity profiles (`bot_profile*.toml`) and the avatar (`agy-tg.jpg`) were loaded relative to the repository root (`parents[2]/config`), breaking packaged wheel installs.
3. Operators had no in-bot notification when a new GitHub Release shipped and had to SSH into the host manually to back up `state.db`, pull, run `uv sync --extra voice`, check `doctor`, and restart `systemd` — risking interrupting live turns or losing `[voice]` extras.

## Decision

### 1. Version Resolution & Bundled Resources

- Introduce `src/agy_tg/version.py` (`resolve_version()`, `parse_semver()`, `is_newer_version()`, `detect_install_kind()`): prefer non-zero `importlib.metadata.version("agy-tg")` and fall back to `git describe --tags --always` (formatted as SemVer `X.Y.Z` or `X.Y.Z+N.g<sha>`) for Git checkouts.
- Move `bot_profile.toml`, `bot_profile.ru.toml`, and `agy-tg.jpg` into `src/agy_tg/resources/` and load them via `importlib.resources.files("agy_tg.resources")` + `as_file()` so wheel and editable installs share a single source of truth.

### 2. Rate-Limit-Safe Release Checker (`updater_check.py`)

- Query `GET https://api.github.com/repos/{AGY_TG_UPDATE_REPO}/releases/latest` over `httpx.AsyncClient` (honoring `AGY_TG_PROXY`).
- Persist `etag`, `last_checked_at`, `last_notified_tag`, `rate_limited_until`, and the latest release metadata in `~/.local/share/agy-tg/update_state.json` (`0600`).
- Send `If-None-Match` (`304 Not Modified` consumes zero GitHub API quota), honor `Retry-After` / `X-RateLimit-Reset` on `403`/`429`, ignore `draft` and `prerelease` tags, and inspect release assets for `SHA256SUMS.txt` + `.bundle`/`.whl`.

### 3. Transactional Self-Update Engine (`updater_apply.py` + `updater_state.py`)

- **Fail-closed gates:** owner-only RBAC (`CB_UPD = CallbackCodec("v")`), single-flight `asyncio.Lock`, active-turns & voice-task guard (`total_active_tasks() == 0`), strict tag validation (`^v\d+\.\d+\.\d+$`), clean Git worktree check, fast-forward ancestry check (`git merge-base --is-ancestor`), and zero `shell=True`.
- **Online SQLite backup:** `sqlite3.Connection.backup()` to `state.db.pre-<tag>.bak` (`0600`) with rotation (keep 3).
- **Extras preservation & offline preflight:** detect `faster_whisper` to choose `uv sync --frozen --extra voice` vs `uv sync --frozen`, then run `uv run agy-tg doctor --json --offline`.
- **Automatic rollback:** if `git merge --ff-only`, `uv sync`, or `doctor --offline` fails, immediately run `git reset --hard <prev_commit>` and re-sync dependencies without restarting the service.
- **Graceful restart & post-boot verification:** write `update_pending.json` (`0600`) and invoke `systemctl --user restart --no-block <unit>` (preventing self-deadlock). On startup, the new process consumes `update_pending.json`, compares `resolve_version()` against `target_tag`, and notifies the owner in Telegram.
- **Package installs:** report availability and instruct manual package upgrade rather than mutating an externally managed environment.

### 4. Admin UI & CLI Surface

- Surface version and `🔄 Updates` / `🆕 Update vX.Y.Z` button inside the owner-only `/access` panel (`updater_ui.py`, `updater_callbacks.py`) with two-step confirmation and full EN/RU `i18n` parity.
- Provide `agy-tg update --check [--json]` and `agy-tg update --apply [--tag vX.Y.Z] [--restart] [--json]` for operators and AI agents.

## Consequences

- Operators receive one-time proactive release alerts with escaped release notes and can upgrade cleanly from Telegram or CLI without breaking active turns or losing voice STT.
- Zero new runtime dependencies are added (`httpx`, `sqlite3`, `importlib.resources`, `git`, `uv`, `systemctl` are already part of the stack).
