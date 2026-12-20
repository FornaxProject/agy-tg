---
title: Мультихост-бэкенды (SSH)
description: Маршрутизация сессий владельца между локальным и удалёнными SSH-хостами с параллельными ходами и независимыми квотами.
---

# Мультихост-бэкенды (SSH)

Для одного сервера ничего настраивать не нужно — хост `local` всегда включён по умолчанию.
Добавьте `~/.config/agy-tg/hosts.toml` (`chmod 0600`), если хотите из одного Telegram-бота управлять и основным 24/7 сервером, и одной или несколькими удалёнными Linux/WSL2-машинами по SSH.

## Гарантии безопасности и архитектуры

- **Только для владельца:** удалённые хосты никогда не доступны гостям (`agy-guest` остаётся строго локальным в Bubblewrap).
- **Zero-Trust SSH:** `agy-tg` вызывает `ssh` напрямую с `BatchMode=yes`, `StrictHostKeyChecking=yes`, жёсткими таймаутами и без `shell=True`.
- **Безопасный удалённый IO:** список проектов, загрузки, артефакты и оригиналы идут через JSON-over-stdin помощник с `O_NOFOLLOW`, root jail и блокировкой секретов (без `sshfs`).
- **Параллельные ходы и независимые квоты:** у каждого хоста свой `AcpClient`, свой `WorkerPool` и независимый аккаунт/квоты Google AI. Переключение хоста в Telegram не прерывает уже запущенный ход на другом хосте.

## 1. Подготовка SSH-доступа

### Вариант А — Прямой SSH по LAN / VPN

На **основном хосте моста** настройте неинтерактивный alias в `~/.ssh/config` и закрепите ключ хоста:

```ini
Host workstation
    HostName 192.0.2.50
    User alice
    IdentityFile ~/.ssh/id_ed25519_workstation
    IdentitiesOnly yes
```

```bash
ssh-keyscan -H 192.0.2.50 >> ~/.ssh/known_hosts
ssh -o BatchMode=yes workstation '~/.local/bin/agy --version'
```

### Вариант Б — Обратный SSH-туннель (NAT / ноутбук / WSL2)

Для ноутбуков и WSL2 за файрволами поднимите исходящий туннель с **удалённой рабочей станции** на основной хост моста по шаблону [agy-tg-tunnel.service.example](https://github.com/FornaxProject/agy-tg/blob/main/deploy/systemd/agy-tg-tunnel.service.example):

```bash
# На удалённой рабочей станции (локальный sshd слушает 127.0.0.1:22)
install -d ~/.config/systemd/user
cp deploy/systemd/agy-tg-tunnel.service.example ~/.config/systemd/user/agy-tg-tunnel.service
$EDITOR ~/.config/systemd/user/agy-tg-tunnel.service   # укажите <primary-bridge-host>
systemctl --user daemon-reload
systemctl --user enable --now agy-tg-tunnel.service
loginctl enable-linger "$USER"
```

Затем на **основном хосте моста** добавьте alias в `~/.ssh/config` (`HostName 127.0.0.1`, `Port 2222`, `HostKeyAlias workstation`) и закрепите его ключ в `~/.ssh/known_hosts`.

## 2. Подключение хоста через `agy-tg host` (рекомендуется)

Править `~/.config/agy-tg/hosts.toml` вручную и перезапускать сервис больше не нужно:

```bash
# Опционально: сгенерировать конфиг обратного туннеля и фрагмент ~/.ssh/config (linux | macos | wsl)
uv run agy-tg host tunnel-config workstation --primary my-bridge-server --port 2222 --platform linux

# Проверить SSH, автоопределить путь к agy, записать hosts.toml (0600) и перечитать без рестарта
uv run agy-tg host add workstation --ssh workstation --label "Workstation" --reload

# Список и проверка здоровья всех хостов
uv run agy-tg host list --json
uv run agy-tg host test --json
```

Перечитать `hosts.toml` на лету можно также из Telegram (`/host → ♻️ Перечитать`) или командой `systemctl --user reload agy-tg.service` (`SIGHUP`) — активные ходы на занятых хостах не прерываются.

Авторизовать или обновить Google OAuth на любом удалённом хосте можно прямо из Telegram через `/access → 🔐 OAuth` (или по кнопке в автоматическом алерте при истечении токена).

## 3. Ручная настройка `~/.config/agy-tg/hosts.toml`

```bash
install -d -m 0700 ~/.config/agy-tg
cp config/hosts.toml.example ~/.config/agy-tg/hosts.toml
chmod 0600 ~/.config/agy-tg/hosts.toml
```

Включите запись удалённого хоста (`enabled = true`):

```toml
[hosts.local]
label = "Основной сервер"

[hosts.workstation]
kind = "ssh"
label = "Рабочая станция"
ssh_target = "workstation"
agy_bin = "~/.local/bin/agy"
projects_root = "~/projects"
brain_root = "~/.gemini/antigravity-cli/brain"
scratch_dir = "~/.local/share/agy-tg/scratch-chat"
max_live_workers = 2
connect_timeout_sec = 5
io_timeout_sec = 15
enabled = true
```

В Telegram используйте `/host` (или кнопку `🖥 Хост` в **📁 Проекты**) для переключения хоста, быстрого старта чата и независимых вкладок в **`📊 Квота`**. Особенности macOS и Windows/WSL2 см. в [macOS и Windows (WSL2)](/ru/how-to/desktop-macos-wsl).
