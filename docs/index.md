---
layout: home

hero:
  name: "agy-tg"
  text: "Telegram Bridge for Google Antigravity ACP"
  tagline: "Multi-topic project workspaces, Zero-Trust Bubblewrap guest isolation, fair 5h/7d quota shares, EN/RU i18n, and local faster-whisper voice STT."
  image:
    light: /banner-light.svg
    dark: /banner-dark.svg
    alt: agy-tg architecture banner
  actions:
    - theme: brand
      text: Quick Start (2 min)
      link: /how-to/quick-start
    - theme: alt
      text: Multi-User Sandbox
      link: /how-to/multi-user-isolation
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
