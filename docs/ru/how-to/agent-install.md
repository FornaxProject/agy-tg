---
title: Установка через AI-агента (Agent-First)
description: Детерминированный неинтерактивный runbook для AI-агентов, устанавливающих agy-tg по поручению пользователя.
---

# Установка через AI-агента (Agent-First)

Это детерминированный runbook для AI-агентов (Antigravity, Claude Code, Codex, Cursor и др.), которым пользователь поручил развернуть или настроить **`agy-tg`** на Linux-хосте.

## Границы участия человека (Stop & Ask)

Агент может автоматизировать всё, **кроме** двух шагов пользователя:
1. **Токен Telegram-бота:** запросите у пользователя `AGY_TG_BOT_TOKEN` от `@BotFather` (или дайте вставить его прямо в `~/.config/agy-tg/env`). **Никогда** не печатайте, не логируйте и не коммитьте токен.
2. **Клик по `claim_`-ссылке:** после первого запуска `agy-tg.service` без `AGY_TG_OWNER_ID` передайте пользователю одноразовую ссылку `FIRST-RUN OWNER CLAIM`, чтобы он нажал **Start** в Telegram.

## Шаг 1 — Клонирование и зависимости

```bash
git clone https://github.com/FornaxProject/agy-tg.git ~/agy-tg
cd ~/agy-tg
uv sync                 # базовый режим (~130 MB RAM в простое)
# Опционально: если пользователь запросил распознавание голоса (≥ 2 GB RAM для base, ≥ 4 GB для small)
# uv sync --extra voice
```

Проверьте CLI:

```bash
uv run agy-tg --version
```

## Шаг 2 — Подготовка `~/.config/agy-tg/env` (`0600`)

```bash
install -d -m 0700 ~/.config/agy-tg
cp .env.example ~/.config/agy-tg/env
chmod 0600 ~/.config/agy-tg/env
```

Задайте минимум:
- `AGY_TG_BOT_TOKEN=<токен от пользователя>`
- `AGY_TG_LOCALE=ru` (или `en`)
- `AGY_TG_TIMEZONE=<IANA-таймзона пользователя, например Europe/Moscow>`
- Оставьте `AGY_TG_OWNER_ID` пустым для автоматической привязки владельца.

## Шаг 3 — Опциональный мультихост (`hosts.toml`)

Только если пользователь попросил подключить удалённую Linux/WSL2-машину по SSH:
1. Настройте SSH-ключ и alias в `~/.ssh/config`, закрепите host key в `~/.ssh/known_hosts` (никогда не отключайте `StrictHostKeyChecking`).
2. Скопируйте `config/hosts.toml.example` в `~/.config/agy-tg/hosts.toml` (`chmod 0600`) и включите нужный хост.

## Шаг 4 — Неинтерактивная диагностика (`agy-tg doctor --json`)

Запустите проверку **до** старта сервиса:

```bash
uv run agy-tg doctor --json
```

Разбор JSON-ответа:
- `"ok": true` → можно запускать сервис.
- Любая проверка со `"status": "fail"` → выполните её `"hint"` и повторите `uv run agy-tg doctor --json` до `"ok": true`.
- Предупреждения (`"status": "warn"`), например `systemd_linger`, устраните до завершения установки.

## Шаг 5 — Установка `systemd --user` и выдача `claim_`-ссылки

```bash
uv run agy-tg setup-systemd --install
systemctl --user daemon-reload
systemctl --user enable --now agy-tg.service
loginctl enable-linger "$USER"
```

Считайте одноразовую ссылку из журнала (не зависайте в `journalctl -f`) и передайте пользователю:

```bash
sleep 2
journalctl --user -u agy-tg.service -n 40 --no-pager | grep "FIRST-RUN OWNER CLAIM" || true
```

## Чеклист готовности

- [ ] `uv run agy-tg doctor --json` возвращает `"ok": true`
- [ ] `systemctl --user is-active agy-tg.service` возвращает `active`
- [ ] `~/.config/agy-tg/env` (и `hosts.toml`, если создан) имеют права `0600`
- [ ] Пользователь перешёл по ссылке `FIRST-RUN OWNER CLAIM` (или `AGY_TG_OWNER_ID` задан заранее)
