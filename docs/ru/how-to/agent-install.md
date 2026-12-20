---
title: Установка через AI-агента (Agent-First)
description: Детерминированный неинтерактивный runbook для AI-агентов, устанавливающих agy-tg по поручению пользователя.
---

# Установка через AI-агента (Agent-First)

Это детерминированный runbook для AI-агентов (Antigravity, Claude Code, Codex, Cursor и др.), которым пользователь поручил развернуть или настроить **`agy-tg`** на Linux, WSL2 или macOS.

## Границы участия человека (Stop & Ask)

Агент может автоматизировать всё, **кроме** двух шагов пользователя:
1. **Токен Telegram-бота:** запросите у пользователя `AGY_TG_BOT_TOKEN` от `@BotFather` (или дайте вставить его прямо в `~/.config/agy-tg/env`). **Никогда** не печатайте, не логируйте и не коммитьте токен.
2. **Клик по `claim_`-ссылке:** после первого запуска `agy-tg.service` без `AGY_TG_OWNER_ID` передайте пользователю одноразовую ссылку `FIRST-RUN OWNER CLAIM`, чтобы он нажал **Start** в Telegram.

## Шаг 1 — Установка CLI (`uv tool` из PyPI или git-репозиторий)

**Рекомендуется (пакет из PyPI — без клонирования репозитория):**

```bash
uv tool install agy-tg               # базовый режим (~130 MB RAM в простое)
# Опционально: если пользователь запросил распознавание голоса (≥ 2 GB RAM для base, ≥ 4 GB для small)
# uv tool install 'agy-tg[voice]'
agy-tg --version
```

*(Альтернатива — установка из исходников для разработки: `git clone https://github.com/FornaxProject/agy-tg.git ~/agy-tg && cd ~/agy-tg && uv sync`, далее запускать команды ниже через `uv run`.)*

## Шаг 2 — Подготовка `~/.config/agy-tg/env` (`0600`)

Запустите неинтерактивный `init` (создаёт файл `0600` атомарно) или запишите `~/.config/agy-tg/env` напрямую:

```bash
agy-tg init --non-interactive --locale ru --timezone Europe/Moscow --projects-root ~/projects --skip-doctor
# Или запишите ~/.config/agy-tg/env (chmod 0600) с AGY_TG_BOT_TOKEN от пользователя.
```

Задайте минимум:
- `AGY_TG_BOT_TOKEN=<токен от пользователя>`
- `AGY_TG_LOCALE=ru` (или `en`)
- `AGY_TG_TIMEZONE=<IANA-таймзона пользователя, например Europe/Moscow>`
- Оставьте `AGY_TG_OWNER_ID` пустым для автоматической привязки владельца.

## Шаг 3 — Опциональный мультихост (`hosts.toml`)

Только если пользователь попросил подключить удалённую Linux/WSL2/macOS-машину по SSH:

```bash
agy-tg host add workstation --ssh workstation --pin-host-key --reload
```

Команда проверяет `agy --version`, закрепляет host key в `~/.ssh/known_hosts` (без отключения `StrictHostKeyChecking`), сохраняет `~/.config/agy-tg/hosts.toml` (`0600`) и перезагружает работающий сервис.

## Шаг 4 — Неинтерактивная диагностика (`agy-tg doctor --json`)

Запустите проверку **до** старта сервиса:

```bash
agy-tg doctor --json
```

Разбор JSON-ответа:
- `"ok": true` → можно запускать сервис.
- Любая проверка со `"status": "fail"` → выполните её `"hint"` и повторите `agy-tg doctor --json` до `"ok": true`.
- Предупреждения (`"status": "warn"`), например `systemd_linger`, устраните до завершения установки.

## Шаг 5 — Установка пользовательского сервиса (`systemd` / `launchd`) и выдача `claim_`-ссылки

```bash
agy-tg setup-service --install
```

Далее выполните команды активации для вашей ОС:

- **Linux / WSL2 (`systemd --user`):**
  ```bash
  systemctl --user daemon-reload
  systemctl --user enable --now agy-tg.service
  loginctl enable-linger "$USER"
  sleep 2
  journalctl --user -u agy-tg.service -n 40 --no-pager | grep "FIRST-RUN OWNER CLAIM" || true
  ```
- **macOS (`launchd` LaunchAgent):**
  ```bash
  launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/io.fornaxproject.agy-tg.plist
  sleep 2
  grep "FIRST-RUN OWNER CLAIM" ~/Library/Logs/agy-tg.out.log ~/Library/Logs/agy-tg.err.log 2>/dev/null || true
  ```

## Чеклист готовности

- [ ] `agy-tg doctor --json` возвращает `"ok": true`
- [ ] Сервис активен (`systemctl --user is-active agy-tg.service` или `launchctl list io.fornaxproject.agy-tg`)
- [ ] `~/.config/agy-tg/env` (и `hosts.toml`, если создан) имеют права `0600`
- [ ] Пользователь перешёл по ссылке `FIRST-RUN OWNER CLAIM` (или `AGY_TG_OWNER_ID` задан заранее)
