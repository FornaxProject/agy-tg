# ADR-0005: Operational Polish (`/status`, In-Flight Recovery) & 1-Command OSS Distribution

- **Status:** Implemented
- **Date:** 2026-12-20
- **Target:** `agy-tg` `v1.6.0`

## Context

By `v1.5.1`, `agy-tg` covered Zero-Trust multi-user isolation, multi-host SSH lifecycle, cross-platform `systemd`/`launchd` service management, and Git checkout self-update. Two high-leverage gaps remained for external OSS adopters and 24/7 operators:

1. **Operational visibility & crash recovery:** runtime metrics were split across `/host`, `/quota`, and `/access`; and if the host OOM-killed or abruptly restarted `agy-tg` mid-turn, the Telegram progress card remained frozen in "Thinking…" forever.
2. **1-command OSS installation:** external users still had to `git clone` and maintain a source checkout rather than running `uv tool install agy-tg` (PyPI) or pulling a signed OCI container from `ghcr.io/fornaxproject/agy-tg`. Packaged installs also lacked automated SHA-256 verified self-updates.

## Decision

### 1. Unified Owner-Only `/status` Dashboard (`status_ui.py`)

- Add `/status` (owner-only, fail-closed in both command and callback dispatch) rendering process version, cached update availability, uptime, stdlib RSS RAM (`/proc/self/status` `VmRSS` with `resource.getrusage` fallback), active task count, per-host online/latency/worker/version rows, guest sandbox state, and local `faster-whisper` load state — plus one-tap links to `/host`, `/quota`, and `Updates`.

### 2. Persistent In-Flight Turn Recovery (`store.py`, `turn_runner.py`, `app.py`)

- Add an additive `in_flight_turns` table in SQLite (`chat_id`, `thread_id`, `message_id`, `session_id`, `host_id`, `label`, `locale`, `started_at`).
- Record `status_id` immediately after sending the progress card in `run_agent_turn` and clear it in `finally`.
- On daemon startup (`_recover_interrupted_turns`), pop any remaining stale rows and edit each orphaned progress card to an explicit localized restart notice while removing the stale `[🚫 Stop]` button.

### 3. SHA-256 Verified Package Self-Update (`updater_pkg.py`)

- Support automated self-updates for `uv tool install` / `pip` package installations alongside Git checkouts:
  - Download `SHA256SUMS.txt` and `agy_tg-<ver>-py3-none-any.whl` from the GitHub Release (enforcing a 20 MB cap).
  - Verify the wheel SHA-256 digest in constant time (`hmac.compare_digest`); fail closed on mismatch before touching the environment.
  - Perform `0600` online SQLite backup, install via `uv tool install --force --reinstall` or `uv pip install`, verify `doctor --json --offline`, and roll back to `agy-tg==<prev>` on preflight failure.

### 4. PyPI Trusted Publishing (OIDC) & Signed GHCR OCI Image

- Add PyPI metadata and an explicit minimal `[tool.hatch.build.targets.sdist]` allowlist to `pyproject.toml`.
- Add `publish-pypi` (`environment: pypi`, `id-token: write`, `pypa/gh-action-pypi-publish@release/v1`) to `.github/workflows/ci.yml` reusing the exact signed artifacts built in `release`.
- Add multi-stage non-root `Dockerfile`, `.dockerignore`, `deploy/docker/docker-compose.yml`, and `publish-ghcr` pushing Cosign-signed images to `ghcr.io/fornaxproject/agy-tg` on stable tags (`v*`), with clear documentation that Bubblewrap guest isolation remains native-Linux only.

## Consequences

- External users can install `agy-tg` in a single command (`uv tool install agy-tg` or `docker compose up -d`) and still receive verified in-bot updates and full `/status` visibility.
- No new runtime dependencies or long-lived PyPI/registry secrets are introduced.
