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

```bash
git clone https://github.com/FornaxProject/agy-tg.git
cd agy-tg
uv sync --extra voice   # без --extra voice — базовый режим ~130 MB RAM
cp .env.example ~/.config/agy-tg/env && chmod 0600 ~/.config/agy-tg/env
uv run agy-tg           # выведет одноразовую ссылку /start claim_<token>
```

## Превью интерфейса

<div style="display: grid; gap: 16px; margin: 20px 0;">
  <img src="/ui-preview-ru.svg" alt="Превью Telegram UI agy-tg" style="width: 100%; border-radius: 12px;" />
</div>

## Карта документации (Diátaxis)

| Раздел | С чего начать |
| :--- | :--- |
| **Руководства (How-To)** | [Быстрый старт и systemd](how-to/quick-start.md) · [Изоляция гостей (Bubblewrap)](how-to/multi-user-isolation.md) · [Локальный голос (STT)](how-to/voice-stt.md) |
| **Архитектура** | [Архитектура и модель угроз](explanation/architecture.md) · [ADR-0001 (EN)](/adr/0001-multi-user-isolation) |
| **Справочник** | [Конфигурация и переменные](reference/configuration.md) |
| **Проект** | [Дорожная карта (EN)](/roadmap) · [AGENTS.md](https://github.com/FornaxProject/agy-tg/blob/main/AGENTS.md) · [Security Policy](https://github.com/FornaxProject/agy-tg/blob/main/SECURITY.md) |
