---
title: macOS и Windows (WSL2)
description: Запуск agy-tg на macOS (launchd) и Windows WSL2 или подключение ноутбука как удалённого SSH-хоста.
---

# macOS и Windows (WSL2)

`agy-tg` работает на **macOS** и **Windows (WSL2)** как в режиме самостоятельного моста владельца, так и в качестве удалённого SSH-хоста для основного 24/7 Linux-сервера.

> **Про изоляцию гостей:** песочница Bubblewrap (`bwrap`) требует Linux (`AGY_TG_GUEST_ENABLED=false` на macOS). Рабочие пространства владельца, квоты, локальный голос, самообновление и мультихост SSH работают на macOS и WSL2 полностью нативно.

## macOS (LaunchAgent / `launchd`)

### 1. Установка и настройка

```bash
git clone https://github.com/FornaxProject/agy-tg.git
cd agy-tg
uv sync
uv run agy-tg init            # скрыто запросит токен, сам найдёт agy в Homebrew и таймзону
uv run agy-tg doctor          # проверит статус LaunchAgent и локальный agy
```

### 2. Установка и запуск LaunchAgent

```bash
uv run agy-tg setup-service --install   # создаст ~/Library/LaunchAgents/io.fornaxproject.agy-tg.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/io.fornaxproject.agy-tg.plist
tail -n 40 ~/Library/Logs/agy-tg.out.log
```

Самообновление из Telegram (`/access → 🔄 Обновления`) автоматически перезапускает сервис через `launchctl kickstart -k`.

### 3. Подключение MacBook к основному Linux-серверу

Включите **System Settings → General → Sharing → Remote Login (SSH)** и сгенерируйте конфиг обратного туннеля для `launchd`:

```bash
uv run agy-tg host tunnel-config macbook --primary my-bridge-server --port 2223 --platform macos
```

`agy-tg` автоматически подставляет `/opt/homebrew/bin` и `~/.local/bin` в `PATH` удалённых SSH-команд, поэтому `agy` и `python3` из Homebrew работают без правки shell rc-файлов.

---

## Windows (WSL2)

### 1. Включение `systemd` в WSL2

Убедитесь, что в `/etc/wsl.conf` внутри Ubuntu WSL2 есть:

```ini
[boot]
systemd=true
```

Перезапустите WSL из PowerShell (`wsl --shutdown`) и снова откройте дистрибутив.

### 2. Чтобы WSL2 не засыпал после закрытия окон

`loginctl enable-linger` держит юзер-сервисы внутри WSL2, но Windows останавливает простаивающую ВМ WSL2 через ~8 секунд после закрытия последнего окна терминала. Добавьте лёгкую задачу при входе в Windows PowerShell (права администратора не нужны):

```powershell
schtasks /Create /TN "WSL-agy-tg-keepalive" /SC ONLOGON /RL LIMITED /TR "wsl.exe -d Ubuntu --exec sleep infinity"
```

### 3. Автономный запуск или подключение как удалённого хоста

- **Самостоятельный мост в WSL2:** `uv run agy-tg init` → `uv run agy-tg setup-service --install` → `systemctl --user enable --now agy-tg.service`.
- **Удалённый узел для 24/7 Linux-сервера:** поставьте `openssh-server` в WSL2 (на `127.0.0.1:22`) и сгенерируйте конфиг туннеля и команду keep-alive:

```bash
uv run agy-tg host tunnel-config laptop-wsl --primary my-bridge-server --port 2222 --platform wsl
```

После чего добавьте узел на основном сервере без рестарта бота:

```bash
uv run agy-tg host add laptop-wsl --ssh laptop-wsl --label "Laptop WSL" --reload
```
