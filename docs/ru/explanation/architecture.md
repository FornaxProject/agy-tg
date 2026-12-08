---
title: Архитектура и модель угроз
description: Модульное устройство, двухпроцессная изоляция, управление воркерами и модель безопасности agy-tg.
---

# Архитектура и модель угроз

## Слои системы

```mermaid
flowchart LR
    TG["Telegram Bot API (long-polling)"] --> Kit["agy_tg.tg_kit (httpx[socks])"]
    Kit --> Ctrl["BridgeController (handlers.py)"]
    Ctrl --> Auth["AuthManager (fail-closed RBAC)"]
    Ctrl --> I18N["i18n (TOML EN/RU)"]
    Ctrl --> Store["SQLite WAL (SessionStore + UserStore)"]
    Ctrl --> Sched["SlotScheduler (бюджет 2 воркера)"]
    Sched --> Admin["admin_acp (Владелец)"]
    Sched --> Guest["agy-guest-ctl + bwrap + guest_acp"]
```

## Ключевые архитектурные решения

1. **Встроенный `tg_kit`:** ноль приватных зависимостей — клиент Telegram API, маскирование токенов, кодек коллбэков и синхронизация профиля встроены в `src/agy_tg/tg_kit/`.
2. **Трёхуровневый пул воркеров (`worker_pool.py`):** немедленная эвикция при смене проекта, LRU-лимит с защитой активных ходов и периодическая очистка простаивающих воркеров без потери истории в SQLite.
3. **Приоритет владельца и FIFO-очередь гостей (`slot_scheduler.py`):** владельцу всегда гарантирован минимум 1 слот (до 2 в простое гостей); гости делят 1 слот по очереди FIFO и останавливаются в `0 MB` RAM после `guest_idle_shutdown_sec`.
4. **Защита от пересечения квот (`quota_guard.py`):** на общем Google-аккаунте одновременные ходы владельца отслеживаются, чтобы их расход не списывался с личного лимита гостя.
5. **Глубокоэшелонированная защита гостей:**
   - отдельный Linux UID (`agy-guest`) и `settings.json` (`0600`);
   - `sudoers` без wildcards (6 фиксированных команд `agy-guest-ctl` + `env_keep` для `AGY_GUEST_UID`);
   - Bubblewrap (`bwrap`) per-UID mount namespace, скрывающий `/home/*` и каталоги других гостей;
   - двунаправленный ACP `session/request_permission` (`GuestPermissionGuard`).
