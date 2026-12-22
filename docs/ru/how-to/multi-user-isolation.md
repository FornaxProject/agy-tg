---
title: Изоляция гостей (Bubblewrap)
description: Развёртывание изолированного Linux-контура agy-guest с per-UID mount namespace через Bubblewrap.
---

# Изоляция гостей (Bubblewrap)

`agy-tg` разделяет выполнение владельца и гостей на два отдельных процесса ОС, благодаря чему гости физически не могут прочитать репозитории владельца, SSH-ключи или рабочие каталоги других гостей.

## 1. Установка гостевого контура

Выполните идемпотентный скрипт от `root`:

```bash
sudo apt-get install -y acl bubblewrap
# Опционально: Python-пакеты, если планируете включать гостевой data-science shell
# sudo apt-get install -y python3-pil python3-matplotlib python3-openpyxl python3-scipy
sudo bash deploy/guest/install-guest.sh "$USER"
```

Скрипт настраивает:
- системного пользователя `agy-guest` (`/var/lib/agy-guest`, `/usr/sbin/nologin`);
- строгий `settings.json` (`0600 agy-guest:agy-guest`, `allowNonWorkspaceAccess: false`, `toolPermission: "ask"`);
- минимальные POSIX ACL на `users/` (`rwx`) и `brain/` (`rX`), оставляя `antigravity-oauth-token` (`0600`) недоступным;
- root-обёртку `/usr/local/libexec/agy-guest-ctl` (`0755 root:root`) и `/etc/sudoers.d/agy-guest` (`0440`) без wildcards;
- синхронизированный `/usr/local/bin/agy` (`sync-bin`).

## 2. Включение и OAuth в боте

Добавьте в `~/.config/agy-tg/env`:

```ini
AGY_TG_GUEST_ENABLED=true
AGY_TG_GUEST_ALLOW_SANDBOX_SHELL=false
```

Перезапустите `agy-tg.service` и пройдите авторизацию гостевого профиля прямо в Telegram: **`🔐 Доступ → 🔑 OAuth → Guest`**.

## 3. Per-Guest Mount Namespace (`bwrap`)

При наличии `/usr/bin/bwrap` обёртка `agy-guest-ctl acp` запускает `agy` внутри изолированного mount namespace (`--ro-bind / /`, `--tmpfs /home`, `--tmpfs .../users` + bind только каталога активного `AGY_GUEST_UID`). При смене гостя `SlotScheduler` автоматически перезапускает `guest_acp` в новом namespace.

## 4. Персональный переключатель песочницы

В карточке пользователя **`🔐 Доступ → Пользователи → <Гость>`** администратор может в реальном времени включать/выключать песочницу Python/Agentic Vision без перезапуска бота. `GuestPermissionGuard` при этом всегда запрещает `BypassSandbox=true`, секреты, LAN-адреса и чужие каталоги.

## 5. Строгий доступ по приглашениям и тихий игнор

Подключение гостей работает **исключительно по приглашениям (invite-only)**:
- Создайте одноразовую SHA-256 ссылку (`TTL 24 ч`) в **`🔐 Доступ → ➕ Создать инвайт`** (доступно только при `AGY_TG_GUEST_ENABLED=true`). Неиспользованные инвайты можно в любой момент отозвать кнопкой **`🗑 Отозвать инвайты`**.
- Любые неавторизованные сообщения и голый `/start` от посторонних пользователей **полностью игнорируются** — без ответов, без записей в SQLite и без уведомлений владельцу.
- Глобальный `default`-список slash-команд очищается при старте, а меню команд выставляется персонально только для владельца и активных гостей (и автоматически очищается при отзыве доступа). Чтобы сохранить своё минималистичное описание бота из `@BotFather`, задайте `AGY_TG_SYNC_BOT_PROFILE=false`.
