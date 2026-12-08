---
layout: home

hero:
  name: "agy-tg"
  text: "Telegram-мост для Google Antigravity ACP"
  tagline: "Работа с проектами по топикам, Zero-Trust песочница Bubblewrap для гостей, честные 5h/7d квоты, EN/RU локализация и локальный голос faster-whisper."
  image:
    light: /banner-light.svg
    dark: /banner-dark.svg
    alt: Баннер архитектуры agy-tg
  actions:
    - theme: brand
      text: Быстрый старт (2 мин)
      link: /ru/how-to/quick-start
    - theme: alt
      text: Изоляция гостей
      link: /ru/how-to/multi-user-isolation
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
