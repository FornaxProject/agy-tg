---
title: Быстрый старт и systemd
description: Установка и запуск agy-tg на Linux за 2 минуты с автоматической привязкой владельца.
---

# Быстрый старт и systemd

## Требования

- Linux-сервер (`x86_64` или `aarch64` / ARM64) с **Python 3.13+** и [`uv`](https://docs.astral.sh/uv/)
- Авторизованный CLI Google Antigravity (`~/.local/bin/agy`)
- Токен бота Telegram от `@BotFather`

## 1. Установка `agy-tg`

### Вариант А — В одну команду из PyPI (`uv tool`)

```bash
uv tool install agy-tg                 # базовая установка (~130 MB RAM в простое)
# uv tool install 'agy-tg[voice]'      # опционально: локальный голос faster-whisper
```

### Вариант Б — Из исходников (`git clone`)

```bash
git clone https://github.com/FornaxProject/agy-tg.git
cd agy-tg
uv sync                 # базовая установка (~130 MB RAM в простое)
# uv sync --extra voice # опционально: локальный голос faster-whisper
```

### Вариант В — Подписанный Docker-образ (`ghcr.io/fornaxproject/agy-tg`)

См. `deploy/docker/docker-compose.yml` (режим моста владельца + удалённые SSH-хосты; песочница Bubblewrap для гостей требует нативный Linux).

## 2. Настройка окружения (`agy-tg init`)

Запустите интерактивный мастер (скрыто запросит токен, создаст `~/.config/agy-tg/env` с правами `0600`, автоопределит таймзону и `agy` в `PATH` и сразу прогонит `doctor`):

```bash
uv run agy-tg init
```

Либо создайте `~/.config/agy-tg/env` вручную из `.env.example`:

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

## 3. Предстартовая проверка (`agy-tg doctor`)

Проверьте права `0600`, локальный `agy`, доступность Telegram API и удалённые SSH-хосты до запуска моста:

```bash
uv run agy-tg doctor
# JSON-вывод для скриптов и AI-агентов:
# uv run agy-tg doctor --json
```

## 4. Запуск через `systemd --user` и привязка владельца

Сгенерируйте и установите `~/.config/systemd/user/agy-tg.service` для текущего каталога, включите `linger` (чтобы сервис не останавливался после выхода из SSH) и считайте одноразовую ссылку владельца:

```bash
uv run agy-tg setup-systemd --install
systemctl --user daemon-reload
systemctl --user enable --now agy-tg.service
loginctl enable-linger "$USER"
journalctl --user -u agy-tg.service -n 40 --no-pager
```

Откройте выведенную одноразовую ссылку (`TTL 10m`) в Telegram (либо запустите `uv run agy-tg` интерактивно):

```text
[agy-tg] FIRST-RUN OWNER CLAIM (TTL 10m): https://t.me/<your_bot>?start=claim_<token>
```

> **Устанавливаете через AI-агента?** Дайте агенту [runbook для Agent-First установки](/ru/how-to/agent-install). Хотите подключить удалённую рабочую станцию по SSH? См. [Мультихост-бэкенды (SSH)](/ru/how-to/multi-host).
