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

```bash
git clone https://github.com/FornaxProject/agy-tg.git
cd agy-tg
uv sync --extra voice   # omit --extra voice for ~130 MB core-only install
cp .env.example ~/.config/agy-tg/env && chmod 0600 ~/.config/agy-tg/env
uv run agy-tg           # prints a 10-minute /start claim_<token> link
```

## Interface Preview

<div style="display: grid; gap: 16px; margin: 20px 0;">
  <img src="/ui-preview-en.svg" alt="agy-tg Telegram UI Preview" style="width: 100%; border-radius: 12px;" />
</div>

## Documentation Map (Diátaxis)

| Section | Start Here |
| :--- | :--- |
| **How-To Guides** | [Quick Start & Systemd](how-to/quick-start.md) · [Multi-User Bubblewrap Isolation](how-to/multi-user-isolation.md) · [Local Voice STT](how-to/voice-stt.md) |
| **Explanation** | [Architecture & Security Model](explanation/architecture.md) · [ADR-0001: Multi-User Isolation](adr/0001-multi-user-isolation.md) |
| **Reference** | [Configuration & Environment](reference/configuration.md) |
| **Project** | [Roadmap](roadmap.md) · [AGENTS.md](https://github.com/FornaxProject/agy-tg/blob/main/AGENTS.md) · [Security Policy](https://github.com/FornaxProject/agy-tg/blob/main/SECURITY.md) |
