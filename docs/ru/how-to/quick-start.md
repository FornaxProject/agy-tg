---
title: Быстрый старт и systemd
description: Установка и запуск agy-tg на Linux за 2 минуты с автоматической привязкой владельца.
---

# Быстрый старт и systemd

## Требования

- Linux-сервер (`x86_64` или `aarch64` / ARM64) с **Python 3.13+** и [`uv`](https://docs.astral.sh/uv/)
- Авторизованный CLI Google Antigravity (`~/.local/bin/agy`)
- Токен бота Telegram от `@BotFather`

## 1. Клонирование и установка

```bash
git clone https://github.com/FornaxProject/agy-tg.git
cd agy-tg
uv sync                 # базовая установка (~130 MB RAM в простое)
# uv sync --extra voice # опционально: локальный голос faster-whisper
```

## 2. Настройка окружения

```bash
install -d -m 0700 ~/.config/agy-tg
cp .env.example ~/.config/agy-tg/env
chmod 0600 ~/.config/agy-tg/env
```

Задайте в `~/.config/agy-tg/env`:

```ini
AGY_TG_BOT_TOKEN=your-botfather-token
AGY_TG_LOCALE=ru
AGY_TG_TIMEZONE=Europe/Moscow
```

Оставьте `AGY_TG_OWNER_ID` пустым для автоматической привязки владельца по одноразовой ссылке.

## 3. Первый запуск и привязка владельца

```bash
uv run agy-tg
```

Откройте выведенную ссылку (`TTL 10m`) в Telegram:

```text
[agy-tg] FIRST-RUN OWNER CLAIM (TTL 10m): https://t.me/<your_bot>?start=claim_<token>
```

## 4. Запуск через `systemd --user`

```bash
install -d ~/.config/systemd/user
sed "s|%h/agy-tg|$PWD|g" deploy/systemd/agy-tg.service > ~/.config/systemd/user/agy-tg.service
systemctl --user daemon-reload
systemctl --user enable --now agy-tg.service
journalctl --user -u agy-tg.service -f
```
