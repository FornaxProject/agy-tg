---
layout: home

hero:
  name: AGY-TG
  text: Telegram Bridge for Google Antigravity ACP
  tagline: Multi-topic project workspaces, Zero-Trust Bubblewrap guest isolation, fair 5h/7d quota shares, EN/RU i18n, and local faster-whisper voice STT.
  image:
    light: /logo-mark-light.svg
    dark: /logo-mark.svg
    alt: agy-tg
  actions:
    - theme: brand
      text: Quick Start (2 min)
      link: /how-to/quick-start
    - theme: brand
      text: Multi-User Sandbox
      link: /how-to/multi-user-isolation
    - theme: alt
      text: Architecture
      link: /explanation/architecture
    - theme: alt
      text: GitHub
      link: https://github.com/FornaxProject/agy-tg

features:
  - icon: "🧭"
    title: "Button-First Telegram UI"
    details: "Persistent Reply bar, editable menus, one-tap /plan /fix /audit commands, pinned topic status cards, and per-user EN/RU language toggle."
  - icon: "🛡️"
    title: "Kernel-Enforced Guest Sandbox"
    details: "Unprivileged agy-guest user, wildcard-free sudoers wrapper, per-UID Bubblewrap mount namespaces, and bidirectional ACP permission guard."
  - icon: "📊"
    title: "Exact Quota Shares & Guard"
    details: "Per-guest 5h/7d percentage caps from float64 usage deltas, shared-account overlap protection, and a private My Limit card for each guest."
  - icon: "🎙️"
    title: "Local Voice STT (faster-whisper)"
    details: "CPU int8 transcription for Telegram voice/audio notes using small model by default, lazy-loaded and auto-unloaded after idle timeout."
---

## Quick Start

Install from [PyPI](https://pypi.org/project/agy-tg/) in one command (Linux, macOS, or Windows WSL2):

```bash
uv tool install agy-tg            # or: uv tool install 'agy-tg[voice]'
agy-tg init                       # writes ~/.config/agy-tg/env (0600) + runs doctor
agy-tg setup-service --install    # installs systemd (Linux/WSL2) or launchd (macOS)
```

Or run the signed container image (`ghcr.io/fornaxproject/agy-tg:latest`) or clone from source — see the [Quick Start guide](how-to/quick-start.md).

## Interface Preview

<div style="display: grid; gap: 16px; margin: 20px 0;">
  <img src="/ui-preview-en.svg" alt="agy-tg Telegram UI Preview" style="width: 100%; border-radius: 12px;" />
</div>

## Documentation Map (Diátaxis)

| Section | Start Here |
| :--- | :--- |
| **How-To Guides** | [Quick Start & PyPI/Docker](how-to/quick-start.md) · [Desktop (macOS & WSL2)](how-to/desktop-macos-wsl.md) · [Multi-Host SSH](how-to/multi-host.md) · [Multi-User Bubblewrap Isolation](how-to/multi-user-isolation.md) · [Local Voice STT](how-to/voice-stt.md) · [Agent-First Install](how-to/agent-install.md) |
| **Explanation** | [Architecture & Security Model](explanation/architecture.md) · [ADR-0001: Multi-User Isolation](adr/0001-multi-user-isolation.md) · [ADR-0005: Status, Recovery & Distribution](adr/0005-status-recovery-and-oss-distribution.md) |
| **Reference** | [Configuration & Environment](reference/configuration.md) |
| **Project** | [Roadmap](roadmap.md) · [AGENTS.md](https://github.com/FornaxProject/agy-tg/blob/main/AGENTS.md) · [Security Policy](https://github.com/FornaxProject/agy-tg/blob/main/SECURITY.md) |
