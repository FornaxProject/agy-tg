<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg">
  <img alt="agy-tg — Interactive Telegram Bridge for Google Antigravity ACP" src="assets/banner-light.svg" width="100%">
</picture>

<p>
  <strong>English</strong> · <a href="README.ru.md">Русский</a>
</p>

<p>
  <a href="https://github.com/FornaxProject/agy-tg/releases"><img src="https://img.shields.io/github/v/release/FornaxProject/agy-tg?style=flat-square&color=c2410c&label=release" alt="Release"></a>
  <a href="https://pypi.org/project/agy-tg/"><img src="https://img.shields.io/pypi/v/agy-tg?style=flat-square&color=c2410c&label=pypi" alt="PyPI"></a>
  <a href="https://github.com/FornaxProject/agy-tg/pkgs/container/agy-tg"><img src="https://img.shields.io/badge/ghcr.io-agy--tg-1f2229?style=flat-square&logo=docker&logoColor=2dd4bf" alt="GHCR"></a>
  <a href="https://github.com/FornaxProject/agy-tg/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/FornaxProject/agy-tg/ci.yml?style=flat-square&color=0f766e&label=ci" alt="CI Status"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.13%2B%20%7C%20uv-1f2229?style=flat-square&logo=python&logoColor=fb923c" alt="Python 3.13+"></a>
  <a href="deploy/guest/install-guest.sh"><img src="https://img.shields.io/badge/sandbox-Linux%20%2B%20Bubblewrap-1f2229?style=flat-square&logo=linux&logoColor=2dd4bf" alt="Linux + Bubblewrap"></a>
  <a href="src/agy_tg/locales/"><img src="https://img.shields.io/badge/i18n-EN%20%7C%20RU-1f2229?style=flat-square&color=0f766e" alt="EN | RU"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0--only-c2410c?style=flat-square" alt="AGPL-3.0-only"></a>
</p>

<p>
  <a href="#quick-start">Quick Start</a> ·
  <a href="#interface-preview">Interface</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#multi-user-isolation">Multi-User Sandbox</a> ·
  <a href="#resource-footprint">Benchmarks</a> ·
  <a href="#design-philosophy--non-goals">Philosophy</a> ·
  <a href="https://fornaxproject.github.io/agy-tg/">Documentation</a> ·
  <a href="llms.txt">AI Agents (<code>llms.txt</code>)</a>
</p>

</div>

---

**`agy-tg`** is a self-hosted, Zero-Trust Telegram bridge for **Google Antigravity** (`agy acp`), built under the [Fornax Project](https://github.com/FornaxProject) umbrella. Control multiple repositories across Telegram Forum Topics — locally or across multiple remote Linux/WSL2 hosts over SSH with parallel turns and independent quotas — onboard family or teammates into kernel-isolated Bubblewrap sandboxes with strict 5h/7d quota shares, and talk hands-free via local `faster-whisper` speech-to-text.

## Quick Start

### Prerequisites

- Linux, macOS, or Windows (WSL2) host with **Python 3.13+**, [`uv`](https://docs.astral.sh/uv/), and authenticated `agy` CLI (`~/.local/bin/agy`).
- A Telegram bot token from `@BotFather`.

### 1. Install & Configure

```bash
# 1-command install from PyPI (recommended):
uv tool install agy-tg                 # or: uv tool install 'agy-tg[voice]'
agy-tg init                            # guided setup: writes ~/.config/agy-tg/env (0600) & runs doctor

# Or from source checkout (also supports Docker: deploy/docker/docker-compose.yml):
# git clone https://github.com/FornaxProject/agy-tg.git && cd agy-tg && uv sync && uv run agy-tg init
```

### 2. Preflight Check, Service Setup & Zero-Config Owner Claim

```bash
uv run agy-tg doctor                 # verify env, agy CLI, Telegram API, and SSH hosts
uv run agy-tg setup-service --install # systemd --user (Linux/WSL) or launchd LaunchAgent (macOS)
# On Linux/WSL:
systemctl --user daemon-reload && systemctl --user enable --now agy-tg.service
loginctl enable-linger "$USER"
journalctl --user -u agy-tg.service -n 40 --no-pager
```

Running on macOS or Windows (WSL2)? See [docs/how-to/desktop-macos-wsl.md](docs/how-to/desktop-macos-wsl.md). Adding remote SSH hosts? Run `uv run agy-tg host add <id> --ssh <alias> --reload` (see [docs/how-to/multi-host.md](docs/how-to/multi-host.md)).

When `AGY_TG_OWNER_ID` is unset on first start, `agy-tg` prints a 10-minute one-time claim link:

```text
[agy-tg] FIRST-RUN OWNER CLAIM (TTL 10m): https://t.me/<your_bot>?start=claim_<token>
```

Open the link in Telegram to claim ownership and unlock the Admin panel (`🔐 Access`).

### Install with an AI Agent (Agent-First)

Give your AI coding agent (Antigravity, Claude Code, Codex, Cursor) this repository URL and point it to [docs/how-to/agent-install.md](docs/how-to/agent-install.md). The agent installs dependencies, configures `~/.config/agy-tg/env` (`0600`), verifies everything non-interactively via `uv run agy-tg doctor --json`, installs the `systemd --user` unit, and hands you the one-time Telegram claim link.

---

## Interface Preview

<img src="assets/ui-preview-en.svg" alt="agy-tg Telegram UI preview for owner workspaces and isolated guest quota allowance" width="100%">

- **Button-First Navigation:** persistent Reply bar, in-place editable menus, paginated project/model/effort/session/artifact pickers, one-tap `/plan` · `/fix` · `/audit` buttons, optional pinned topic status cards, and live `🌐 EN / RU` per-user language switching.
- **Resilient Live Turns:** editable progress card with periodic timer, `[🚫 Stop]` cancel, mid-turn steering, fence-safe Markdown chunking, inbound photos/documents, outbound image galleries with lossless `Originals`, and native `ask_question` interactive buttons.
- **Industrial Self-Update & Release Alerts:** ETag-cached GitHub Release watchdog notifying the owner on new stable releases, plus transactional upgrades from `/access → 🔄 Updates` or `agy-tg update --apply --restart` (active-turns guard, `0600` online SQLite backup, `[voice]` extra preservation, offline `doctor` preflight with automatic rollback, and post-boot confirmation).
- **Multi-Host Execution Backends (`hosts.toml`):** optionally route owner topics to remote Linux/WSL2 workstations over Zero-Trust SSH (`StrictHostKeyChecking=yes`, reverse-tunnel friendly) with `/host` switching, parallel background turns across hosts, and independent per-host `/quota` tabs. See [config/hosts.toml.example](config/hosts.toml.example) and [docs/how-to/multi-host.md](docs/how-to/multi-host.md).
- **Local Voice-to-Text:** optional `faster-whisper` (`small`, CPU `int8`) transcribes Telegram `voice`/`audio` locally without external APIs and unloads from RAM automatically after 10 minutes idle.

---

## Architecture

```mermaid
flowchart TD
    Owner["Owner (DM &amp; Forum Topics)"] --> Bot["agy-tg (Python 3.13 · SQLite WAL · i18n)"]
    Guest["Guests (DM-only · RBAC + Quotas)"] --> Bot
    Bot --> Voice["Optional VoiceTranscriber (faster-whisper int8)"]
    Bot --> AdminACP["admin_acp (agy acp --process-per-session)"]
    Bot --> Sched["SlotScheduler (2-worker budget, FIFO guest queue)"]
    Sched --> Ctl["sudo -n /usr/local/libexec/agy-guest-ctl acp"]
    Ctl --> Bwrap["Bubblewrap (ro / · tmpfs /home · per-UID bind)"]
    Bwrap --> GuestACP["agy-guest: agy acp --sandbox + GuestPermissionGuard"]
```

---

## Multi-User Isolation

Provision the unprivileged `agy-guest` Linux user, least-privilege POSIX ACLs, hardened `settings.json`, wildcard-free `sudoers` rules, and Bubblewrap mount-namespace isolation with one idempotent command:

```bash
sudo apt-get install -y acl bubblewrap
# Optional: Python data-science packages if enabling guest sandbox shell
# sudo apt-get install -y python3-pil python3-matplotlib python3-openpyxl python3-scipy
sudo bash deploy/guest/install-guest.sh "$USER"
```

Set `AGY_TG_GUEST_ENABLED=true` in `~/.config/agy-tg/env`, restart `agy-tg.service`, and authenticate the guest profile directly in Telegram via **`🔐 Access → 🔑 OAuth → Guest`** (pasted OAuth URLs/codes are deleted immediately and scrubbed from logs).

- **Per-guest mount namespace:** `SlotScheduler` passes `AGY_GUEST_UID` via scoped `env_keep` and recycles `guest_acp` when switching between different guests so Guest A cannot even see Guest B's directory or `/home/*`.
- **Per-user sandbox shell toggle:** grant or revoke sandboxed Python/Agentic Vision execution live per guest in the Admin UI without restarting the service.
- **Fair quota shares:** per-guest 5h and weekly percentage caps (`10%` default via `agy usage --json` float64 deltas), shared-account overlap protection, and a private `📊 My limit` view for each guest.
- **Automatic binary sync:** `ExecStartPre` runs `agy-guest-ctl sync-bin` to keep `/usr/local/bin/agy` synchronized after `agy update`.

---

## Resource Footprint

Verified on cold-start installations across both **x86_64** (Debian 13 VM, 2–4 vCPU) and **ARM64 (`aarch64`)** (Orange Pi Zero 3, 4 GB RAM, Armbian Debian 13):

| State | Measured RAM | Notes |
| --- | --- | --- |
| Bridge idle (`agy-tg` + `admin_acp` idle) | **~130 MB** | `guest_acp` stays stopped (`0 MB`) until a guest writes |
| Active ACP worker | **~340 MB** | Hard 2-worker budget with 3-tier LRU + idle GC eviction |
| Voice STT `base` (`int8`, `vad_filter=True`) | **368–662 MB** peak RSS | Recommended for 2 GB RAM VMs & ARM64 SBCs (`1.3s` x86_64 / `8.5s` Cortex-A53 for 5s audio); auto-unloads after `600s` |
| Voice STT `small` (`int8`, default) | **754–1520 MB** peak RSS | Recommended for hosts with **≥ 4 GB RAM** (`~2s` 4 vCPU AVX2 / `24.6s` Cortex-A53); auto-unloads after `600s` |

---

## Design Philosophy & Non-Goals

- **Zero-Trust by default:** fail-closed RBAC, wildcard-free `sudoers`, OS-level user and mount-namespace boundaries, zero plaintext secrets in logs or Git.
- **Zero-broker pragmatism:** `systemd --user` + SQLite WAL + optional direct/reverse SSH backends — no Redis, no Postgres, no `sshfs`, and no mandatory Docker daemon.
- **Non-Goals:** `agy-tg` is intentionally focused on Google Antigravity (`agy acp`) over Telegram. A broader multi-agent Go appliance with embedded Web UI, split-egress proxy, and Git workspace sync is in development under the [Fornax Project](https://github.com/FornaxProject) umbrella (*Fornax*, upcoming).

---

## Supply-Chain Verification

Every tagged GitHub release ships with `SHA256SUMS.txt`, Keyless Sigstore Cosign `.bundle` signatures, SPDX SBOM (`.spdx.json`), and SLSA Build Provenance:

```bash
sha256sum -c SHA256SUMS.txt --ignore-missing
gh attestation verify agy_tg-*.whl --repo FornaxProject/agy-tg
```

## Contributing & Security

- Quality gates: `task check` (`ruff`, `mypy --strict`, config smoke, `pytest` including `test_i18n_parity`) and `task ci` (`gitleaks` + `uv lock --check` + `task check`).
- Adding a new language requires a single TOML file in `src/agy_tg/locales/` passing `test_i18n_parity`.
- See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

Licensed under the **GNU Affero General Public License v3.0 (`AGPL-3.0-only`)**. See [LICENSE](LICENSE) for full terms.
