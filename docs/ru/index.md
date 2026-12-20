---
layout: home

hero:
  name: AGY-TG
  text: Telegram-мост для Google Antigravity ACP
  tagline: Работа с проектами по топикам, Zero-Trust песочница Bubblewrap для гостей, честные 5h/7d квоты, EN/RU локализация и локальный голос faster-whisper.
  image:
    light: /logo-mark-light.svg
    dark: /logo-mark.svg
    alt: agy-tg
  actions:
    - theme: brand
      text: Быстрый старт (2 мин)
      link: /ru/how-to/quick-start
    - theme: brand
      text: Изоляция гостей
      link: /ru/how-to/multi-user-isolation
    - theme: alt
      text: Архитектура
      link: /ru/explanation/architecture
    - theme: alt
      text: GitHub
      link: https://github.com/FornaxProject/agy-tg

features:
  - icon: "🧭"
    title: "Кнопочный интерфейс Telegram"
    details: "Постоянная Reply-панель, редактируемые меню, быстрые кнопки /plan /fix /audit, закрепляемая статус-карта топика и переключатель EN/RU на пользователя."
  - icon: "🛡️"
    title: "Ядерная изоляция гостей"
    details: "Отдельный пользователь agy-guest, sudoers без wildcards, per-UID mount namespace через Bubblewrap и двунаправленный ACP permission guard."
  - icon: "📊"
    title: "Точные квоты и защита"
    details: "Лимиты 5h/7d в процентах по float64-дельтам, защита от пересечения с ходами владельца и личный экран «Мой лимит» для каждого гостя."
  - icon: "🎙️"
    title: "Локальный голос (faster-whisper)"
    details: "CPU int8 распознавание голосовых и аудио через модель small по умолчанию с ленивой загрузкой и автовыгрузкой из RAM."
---

## Быстрый старт

Установка из [PyPI](https://pypi.org/project/agy-tg/) одной командой (Linux, macOS или Windows WSL2):

```bash
uv tool install agy-tg            # или: uv tool install 'agy-tg[voice]'
agy-tg init                       # создаст ~/.config/agy-tg/env (0600) + проверит doctor
agy-tg setup-service --install    # настроит systemd (Linux/WSL2) или launchd (macOS)
```

Также доступны подписанный Docker-образ (`ghcr.io/fornaxproject/agy-tg:latest`) и установка из исходников — см. [Быстрый старт](how-to/quick-start.md).

## Превью интерфейса

<div style="display: grid; gap: 16px; margin: 20px 0;">
  <img src="/ui-preview-ru.svg" alt="Превью Telegram UI agy-tg" style="width: 100%; border-radius: 12px;" />
</div>

## Карта документации (Diátaxis)

| Раздел | С чего начать |
| :--- | :--- |
| **Руководства (How-To)** | [Быстрый старт (PyPI / Docker)](how-to/quick-start.md) · [Десктоп (macOS и WSL2)](how-to/desktop-macos-wsl.md) · [Мультихост SSH](how-to/multi-host.md) · [Изоляция гостей (Bubblewrap)](how-to/multi-user-isolation.md) · [Локальный голос (STT)](how-to/voice-stt.md) · [Установка через AI-агента](how-to/agent-install.md) |
| **Архитектура** | [Архитектура и модель угроз](explanation/architecture.md) · [ADR-0001 (EN)](/adr/0001-multi-user-isolation) · [ADR-0005 (EN)](/adr/0005-status-recovery-and-oss-distribution) |
| **Справочник** | [Конфигурация и переменные](reference/configuration.md) |
| **Проект** | [Дорожная карта (EN)](/roadmap) · [AGENTS.md](https://github.com/FornaxProject/agy-tg/blob/main/AGENTS.md) · [Security Policy](https://github.com/FornaxProject/agy-tg/blob/main/SECURITY.md) |
