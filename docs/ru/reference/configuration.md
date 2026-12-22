---
title: Конфигурация и переменные
description: Справочник всех переменных AGY_TG_*, загружаемых из ~/.config/agy-tg/env.
---

# Конфигурация и переменные

Все настройки имеют префикс `AGY_TG_` и читаются из `~/.config/agy-tg/env` (`0600`) или переменных окружения процесса.

## Основные настройки

| Переменная | По умолчанию | Описание |
| --- | --- | --- |
| `AGY_TG_BOT_TOKEN` | *(обязательно)* | Токен бота от `@BotFather` |
| `AGY_TG_OWNER_ID` | не задан | Числовой Telegram ID владельца; оставьте пустым для `/start claim_<token>` |
| `AGY_TG_LOCALE` | `en` | Язык интерфейса и промптов по умолчанию (`en` или `ru`); меняется на каждого пользователя в меню |
| `AGY_TG_TIMEZONE` | `UTC` | IANA-таймзона для времени сброса квот (например, `Europe/Moscow`) |
| `AGY_TG_PROJECTS_ROOT` | `~/projects` | Корневая папка проектов (сканируется динамически) |
| `AGY_TG_AGY_BIN` | `which agy` / `~/.local/bin/agy` | Путь к бинарю `agy` CLI владельца (автопоиск в `PATH` при наличии) |
| `AGY_TG_DEFAULT_MODEL` | `gemini-4-neon` | Модель по умолчанию для владельца |
| `AGY_TG_DEFAULT_EFFORT` | `high` | Уровень мышления (`low`, `medium`, `high`, `xhigh`, `max`) |
| `AGY_TG_SYNC_BOT_PROFILE` | `true` | Синхронизировать имя, описание и аватар бота при старте (`false` сохраняет ручной профиль из `@BotFather`) |
| `AGY_TG_PROXY` | не задан | Опциональный HTTP/SOCKS5 прокси для Telegram Bot API |

## Пул воркеров и квоты

| Переменная | По умолчанию | Описание |
| --- | --- | --- |
| `AGY_TG_MAX_LIVE_WORKERS` | `2` | Максимум одновременно живых ACP-воркеров владельца |
| `AGY_TG_MAX_TOTAL_WORKERS` | `2` | Общий бюджет живых воркеров (владелец + гости) |
| `AGY_TG_WORKER_IDLE_TTL_SEC` | `1800` | Закрытие простаивающего воркера через N секунд |
| `AGY_TG_OWNER_TURN_TIMEOUT_SEC` | `3600` | Максимальная длительность хода владельца в секундах (`0` = без лимита) |
| `AGY_TG_QUOTA_WARN_PCT` | `15` | Порог фонового предупреждения о низком остатке квоты |

## Мультипользовательский контур гостей

| Переменная | По умолчанию | Описание |
| --- | --- | --- |
| `AGY_TG_GUEST_ENABLED` | `false` | Включить изолированный контур `agy-guest` (требует `install-guest.sh`) |
| `AGY_TG_GUEST_ALLOW_SANDBOX_SHELL` | `false` | Дефолт песочницы Python/Vision (переключается на каждого гостя в Админ-UI) |
| `AGY_TG_GUEST_DEFAULT_MODEL` | `gemini-4-carbon` | Модель гостей по умолчанию |
| `AGY_TG_GUEST_DEFAULT_EFFORT` | `low` | Усилие гостей по умолчанию |
| `AGY_TG_GUEST_DEFAULT_LIMIT_5H_PCT` | `10.0` | 5-часовой лимит гостя в % (`0` = без лимита) |
| `AGY_TG_GUEST_DEFAULT_LIMIT_WEEKLY_PCT` | `10.0` | Недельный лимит гостя в % (`0` = без лимита) |
| `AGY_TG_GUEST_TURN_TIMEOUT_SEC` | `240` | Максимальная длительность одного хода гостя |
| `AGY_TG_GUEST_IDLE_SHUTDOWN_SEC` | `1200` | Остановка `guest_acp` до `0 MB` RAM после простоя |

## Локальный голос (STT)

| Переменная | По умолчанию | Описание |
| --- | --- | --- |
| `AGY_TG_VOICE_ENABLED` | `true` | Включить распознавание голоса (при установленном extra `voice`) |
| `AGY_TG_VOICE_MODEL` | `small` | Модель `faster-whisper` (`tiny`, `base`, `small`, `medium`) |
| `AGY_TG_VOICE_LANGUAGE` | не задан | Принудительный код языка (`ru`, `en`); без параметра — автоопределение |
| `AGY_TG_VOICE_IDLE_UNLOAD_SEC` | `600` | Выгрузка модели из RAM после простоя |
| `AGY_TG_VOICE_MAX_BYTES` | `20971520` | Максимальный размер входящего аудио (20 МБ) |

## Мультихост-бэкенды (SSH)

Удалённые SSH-бэкенды опциональны и доступны только владельцу (`local` всегда активен). См. [Мультихост-бэкенды (SSH)](/ru/how-to/multi-host) и `config/hosts.toml.example`.

| Переменная | По умолчанию | Описание |
| --- | --- | --- |
| `AGY_TG_HOSTS_FILE` | `~/.config/agy-tg/hosts.toml` | Путь к опциональному TOML-реестру хостов (права `0600`) |
| `AGY_TG_HOSTS_JSON` | не задан | Опциональный JSON-словарь хостов (переопределяет `hosts.toml`) |
| `AGY_TG_HOST_HEALTH_INTERVAL_SEC` | `60` | Интервал фоновых проверок SSH-хостов в секундах (`0` отключает) |

## Самообновление и уведомления о релизах

Фоновая проверка GitHub Releases (с кэшированием `ETag` и соблюдением rate limits) и транзакционное обновление только для владельца: online-бэкап `state.db`, офлайн preflight `doctor`, автооткат при сбое и мягкий перезапуск `systemd`.

| Переменная | По умолчанию | Описание |
| --- | --- | --- |
| `AGY_TG_UPDATE_CHECK_ENABLED` | `true` | Включить фоновые уведомления владельцу о новых релизах |
| `AGY_TG_UPDATE_CHECK_INTERVAL_SEC` | `3600` | Интервал проверок в секундах (1 час, кэшируется по ETag; `0` отключает фоновый цикл) |
| `AGY_TG_UPDATE_REPO` | `FornaxProject/agy-tg` | Репозиторий GitHub `owner/repo` для `/releases/latest` |
| `AGY_TG_UPDATE_SYSTEMD_UNIT` | `agy-tg.service` | Пользовательский юнит для `systemctl --user restart --no-block` |
| `AGY_TG_UPDATE_ALLOW_SELF_APPLY` | `true` | Разрешить запуск обновления из Админ-UI в Telegram |

## Подкоманды CLI

| Команда | Назначение |
| --- | --- |
| `uv run agy-tg` (или `run`) | Запуск Telegram-моста |
| `uv run agy-tg init [--non-interactive]` | Интерактивный мастер создания `~/.config/agy-tg/env` (`0600`) и запуска `doctor` |
| `uv run agy-tg doctor [--json] [--offline]` | Неинтерактивная диагностика env, Telegram API, песочницы и SSH-хостов |
| `uv run agy-tg setup-service [--platform auto\|systemd\|launchd] [--install]` | Генерация или установка пользовательской службы ОС (`systemd --user` на Linux/WSL, `launchd` LaunchAgent на macOS) |
| `uv run agy-tg setup-systemd [--dir PATH] [--install]` | Генерация или установка `~/.config/systemd/user/agy-tg.service` (с поддержкой `ExecReload` / `SIGHUP`) |
| `uv run agy-tg host {list\|test\|add\|remove\|tunnel-config}` | Управление удалёнными SSH-хостами в `hosts.toml` (`0600`), проверка здоровья, hot-reload (`--reload`) и генерация туннелей |
| `uv run agy-tg update --check [--json]` | Проверка свежего стабильного релиза на GitHub (с `ETag`) |
| `uv run agy-tg update --apply [--tag vX.Y.Z] [--restart] [--json]` | Бэкап `state.db`, fast-forward Git checkout, `uv sync`, preflight `doctor --offline` (автооткат при сбое) и опциональный рестарт `systemd` |
| `uv run agy-tg --version` | Вывод версии `agy-tg` (с fallback через `git describe --tags`) |
