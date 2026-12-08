# AGENTS.md — `agy-tg` Engineering Charter

> Canonical instructions for AI coding agents and human contributors working on **`FornaxProject/agy-tg`**.

## Project Overview

| Key | Value |
| --- | --- |
| **Domain** | Interactive Telegram chat bridge for Google Antigravity (`agy acp`) with Zero-Trust multi-user guest isolation and local voice STT |
| **Tech Stack** | Python 3.13+ · `uv` · embedded `tg_kit` (`httpx[socks]`) · `pydantic-settings` · `structlog` · stdlib `sqlite3` (WAL) · optional `faster-whisper` (`[voice]`) |
| **Isolation** | Two-process architecture: owner `admin_acp` + isolated `agy-guest` Linux user behind root-owned `/usr/local/libexec/agy-guest-ctl` and per-guest Bubblewrap (`bwrap`) mount namespaces |
| **License** | `AGPL-3.0-only` |

## Engineering Invariants

1. **Strict Modularity**: Keep source modules focused and readable (target `< 200` lines, hard ceiling `250` lines for new files).
2. **Strict Typing & Zero Hacks**: `mypy --strict` must pass with 0 errors and zero `# type: ignore`.
3. **Zero-Trust Security**:
   - Fail-closed RBAC (`AuthManager`), per-user `user_id` scoping on sessions/artifacts/quotas.
   - Never log bot tokens, OAuth codes, or invite secrets (`redact_bot_tokens` + `redact_sensitive_tokens`).
   - Always `escape_html()` untrusted content in Telegram HTML messages.
   - Never use `shell=True`; keep `sudoers` strictly allowlisted with zero wildcards.
4. **i18n Parity**: All user-facing UI strings live in `src/agy_tg/locales/{en,ru}.toml` and must pass `test_i18n_parity`.
5. **Hermetic Tests**: Unit tests must be deterministic, use `tmp_path` + fake Telegram/ACP doubles, and never touch host state or live networks.

## Quality Gates

```bash
task check   # ruff check, ruff format --check, mypy --strict, config smoke, pytest
task ci      # gitleaks + uv lock --check + task check
```
