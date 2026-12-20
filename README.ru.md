<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg">
  <img alt="agy-tg — Интерактивный Telegram-мост для Google Antigravity ACP" src="assets/banner-light.svg" width="100%">
</picture>

<p>
  <a href="README.md">English</a> · <strong>Русский</strong>
</p>

<p>
  <a href="https://github.com/FornaxProject/agy-tg/releases"><img src="https://img.shields.io/github/v/release/FornaxProject/agy-tg?style=flat-square&color=c2410c&label=release" alt="Release"></a>
  <a href="https://pypi.org/project/agy-tg/"><img src="https://img.shields.io/pypi/v/agy-tg?style=flat-square&color=c2410c&label=pypi" alt="PyPI"></a>
  <a href="https://github.com/FornaxProject/agy-tg/pkgs/container/agy-tg"><img src="https://img.shields.io/badge/ghcr.io-agy--tg-1f2229?style=flat-square&logo=docker&logoColor=2dd4bf" alt="GHCR"></a>
  <a href="https://github.com/FornaxProject/agy-tg/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/FornaxProject/agy-tg/ci.yml?style=flat-square&color=0f766e&label=ci" alt="CI Status"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.13%2B%20%7C%20uv-1f2229?style=flat-square&logo=python&logoColor=fb923c" alt="Python 3.13+"></a>
  <a href="deploy/guest/install-guest.sh"><img src="https://img.shields.io/badge/sandbox-Linux%20%2B%20Bubblewrap-1f2229?style=flat-square&logo=linux&logoColor=2dd4bf" alt="Linux + Bubblewrap"></a>
  <a href="src/agy_tg/locales/"><img src="https://img.shields.io/badge/i18n-EN%20%7C%20RU-1f2229?style=flat-square&color=0f766e" alt="EN | RU"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0--only-c2410c?style=flat-square" alt="AGPL-3.0-only"></a>
</p>

<p>
  <a href="#быстрый-старт">Быстрый старт</a> ·
  <a href="#превью-интерфейса">Интерфейс</a> ·
  <a href="#архитектура">Архитектура</a> ·
  <a href="#изоляция-гостей">Изоляция гостей</a> ·
  <a href="#потребление-ресурсов">Ресурсы</a> ·
  <a href="#философия-и-границы-проекта">Философия</a> ·
  <a href="https://fornaxproject.github.io/agy-tg/ru/">Документация</a> ·
  <a href="llms.txt">Для AI-агентов (<code>llms.txt</code>)</a>
</p>

</div>

---

**`agy-tg`** — self-hosted Telegram-мост с архитектурой Zero-Trust для **Google Antigravity** (`agy acp`), входящий в экосистему [Fornax Project](https://github.com/FornaxProject). Управляйте проектами по топикам супергрупп — локально и на удалённых Linux/WSL2-хостах по SSH с параллельными ходами и независимыми квотами, выдавайте гостям доступ в изолированную песочницу Bubblewrap с жёсткими 5h/7d лимитами и диктуйте задачи голосом через локальный `faster-whisper`.

## Быстрый старт

### Требования

- Linux, macOS или Windows (WSL2) хост с **Python 3.13+**, [`uv`](https://docs.astral.sh/uv/) и авторизованным `agy` CLI (`~/.local/bin/agy`).
- Токен Telegram-бота от `@BotFather`.

### 1. Установка и настройка

```bash
# Установка в 1 команду из PyPI (рекомендуется):
uv tool install agy-tg                 # или: uv tool install 'agy-tg[voice]'
agy-tg init                            # мастер настройки: создаст ~/.config/agy-tg/env (0600) и проверит doctor

# Либо из исходников (также доступен Docker: deploy/docker/docker-compose.yml):
# git clone https://github.com/FornaxProject/agy-tg.git && cd agy-tg && uv sync && uv run agy-tg init
```

### 2. Проверка, установка сервиса и привязка владельца (без ручных ID)

```bash
uv run agy-tg doctor                 # проверка env, agy CLI, Telegram API и SSH-хостов
uv run agy-tg setup-service --install # systemd --user (Linux/WSL) или launchd (macOS)
# На Linux/WSL:
systemctl --user daemon-reload && systemctl --user enable --now agy-tg.service
loginctl enable-linger "$USER"
journalctl --user -u agy-tg.service -n 40 --no-pager
```

Ставите на macOS или Windows (WSL2)? См. [docs/ru/how-to/desktop-macos-wsl.md](docs/ru/how-to/desktop-macos-wsl.md). Подключаете удалённые SSH-хосты? Выполните `uv run agy-tg host add <id> --ssh <alias> --reload` (см. [docs/ru/how-to/multi-host.md](docs/ru/how-to/multi-host.md)).

Если `AGY_TG_OWNER_ID` не задан при первом запуске, бот выведет одноразовую ссылку (TTL 10 минут):

```text
[agy-tg] FIRST-RUN OWNER CLAIM (TTL 10m): https://t.me/<your_bot>?start=claim_<token>
```

Откройте ссылку в Telegram — вы станете владельцем и получите доступ к панели **`🔐 Доступ`**.

### Установка через AI-агента (Agent-First)

Дайте своему AI-агенту (Antigravity, Claude Code, Codex, Cursor) ссылку на репозиторий и [docs/ru/how-to/agent-install.md](docs/ru/how-to/agent-install.md). Агент сам установит зависимости, подготовит `~/.config/agy-tg/env` (`0600`), прогонит неинтерактивную проверку `uv run agy-tg doctor --json`, поднимет `systemd --user` сервис и передаст вам одноразовую `claim_`-ссылку.

---

## Превью интерфейса

<img src="assets/ui-preview-ru.svg" alt="Превью Telegram UI agy-tg для топика владельца и личного лимита гостя" width="100%">

- **Кнопочный интерфейс:** постоянная Reply-панель, редактируемые экраны выбора проектов/моделей/усилия/сессий/артефактов, быстрые кнопки `/plan` · `/fix` · `/audit`, опциональная закреплённая статус-карта топика и мгновенное переключение языка `🌐 EN / RU` на каждого пользователя.
- **Устойчивые живые ходы:** редактируемая карточка прогресса с таймером, `[🚫 Стоп]`, уточнения на лету, безопасное разбиение Markdown-блоков, приём фото/документов, отправка галерей с кнопкой `📎 Оригиналы` и интерактивные опросы `ask_question`.
- **Самообновление и уведомления о релизах:** фоновый watchdog GitHub Releases (с `ETag` и rate-limit backoff) уведомляет владельца о свежих стабильных релизах; транзакционное обновление из `/access → 🔄 Обновления` или `agy-tg update --apply --restart` (проверка активных задач, online-бэкап SQLite `0600`, сохранение `[voice]`, офлайн preflight `doctor` с автооткатом и подтверждение после рестарта).
- **Мультихост-бэкенды (`hosts.toml`):** опционально подключайте удалённые Linux/WSL2-станции по Zero-Trust SSH (`StrictHostKeyChecking=yes`, поддержка обратного туннеля) с переключением `/host`, параллельными ходами между хостами и независимыми вкладками квот в `/quota`. См. [config/hosts.toml.example](config/hosts.toml.example) и [docs/ru/how-to/multi-host.md](docs/ru/how-to/multi-host.md).
- **Локальный голос (STT):** опциональный `faster-whisper` (`small`, CPU `int8`) распознаёт `voice`/`audio` локально без внешних облаков и автоматически выгружается из RAM через 10 минут простоя.

---

## Архитектура

```mermaid
flowchart TD
    Owner["Владелец (ЛС и топики)"] --> Bot["agy-tg (Python 3.13 · SQLite WAL · i18n)"]
    Guest["Гости (только ЛС · RBAC + квоты)"] --> Bot
    Bot --> Voice["Опциональный VoiceTranscriber (faster-whisper int8)"]
    Bot --> AdminACP["admin_acp (agy acp --process-per-session)"]
    Bot --> Sched["SlotScheduler (бюджет 2 воркера, FIFO-очередь)"]
    Sched --> Ctl["sudo -n /usr/local/libexec/agy-guest-ctl acp"]
    Ctl --> Bwrap["Bubblewrap (ro / · tmpfs /home · per-UID bind)"]
    Bwrap --> GuestACP["agy-guest: agy acp --sandbox + GuestPermissionGuard"]
```

---

## Изоляция гостей

Подготовка системного пользователя `agy-guest`, POSIX ACL, строгого `settings.json`, правил `sudoers` без wildcards и mount-namespace изоляции Bubblewrap выполняется одной идемпотентной командой:

```bash
sudo apt-get install -y acl bubblewrap
# Опционально: Python-пакеты, если планируете включать гостевой data-science shell
# sudo apt-get install -y python3-pil python3-matplotlib python3-openpyxl python3-scipy
sudo bash deploy/guest/install-guest.sh "$USER"
```

Включите `AGY_TG_GUEST_ENABLED=true` в `~/.config/agy-tg/env`, перезапустите `agy-tg.service` и авторизуйте гостевой профиль прямо в Telegram через **`🔐 Доступ → 🔑 OAuth → Guest`** (вставленные OAuth-коды удаляются из чата мгновенно и вырезаются из логов).

- **Per-guest mount namespace:** `SlotScheduler` передаёт `AGY_GUEST_UID` через ограниченный `env_keep` и перезапускает `guest_acp` при смене гостя — гость A физически не видит каталог гостя B и `/home/*`.
- **Переключатель песочницы на пользователя:** разрешайте или отзывайте Python/Agentic Vision в песочнице для конкретного гостя в реальном времени из Админ-UI.
- **Справедливые лимиты:** 5-часовые и недельные квоты (`10%` по умолчанию по float64-дельтам `agy usage --json`), защита от пересечения с ходами владельца и личный экран `📊 Мой лимит` для каждого гостя.
- **Авто-синхронизация бинаря:** `ExecStartPre` запускает `agy-guest-ctl sync-bin` при каждом старте сервиса после `agy update`.

---

## Потребление ресурсов

Подтверждено на чистых установках с нуля на **x86_64** (Debian 13 VM, 2–4 vCPU) и **ARM64 (`aarch64`)** (Orange Pi Zero 3, 4 GB RAM, Armbian Debian 13):

| Состояние | Реальное потребление RAM | Примечание |
| --- | --- | --- |
| Простой (`agy-tg` + `admin_acp` idle) | **~130 MB** | `guest_acp` выключен (`0 MB`) до первого сообщения гостя |
| Активный ACP-воркер | **~340 MB** | Жёсткий бюджет 2 воркеров с 3-уровневой эвикцией и idle GC |
| Голос `base` (`int8`, `vad_filter=True`) | **368–662 MB** пик RSS | Рекомендуется для 2 GB RAM VM и ARM64 SBC (`1.3 с` x86_64 / `8.5 с` Cortex-A53 на 5 с аудио); автовыгрузка через `600s` |
| Голос `small` (`int8`, по умолчанию) | **754–1520 MB** пик RSS | Рекомендуется для хостов с **≥ 4 GB RAM** (`~2 с` 4 vCPU AVX2 / `24.6 с` Cortex-A53); автовыгрузка через `600s` |

---

## Философия и границы проекта

- **Zero-Trust по умолчанию:** fail-closed RBAC, `sudoers` без wildcards, ядерная изоляция пользователя и mount namespace, ноль секретов в логах и Git.
- **Прагматичность без брокеров:** `systemd --user` + SQLite WAL + опциональные SSH-бэкенды — без Redis, Postgres, `sshfs` и обязательного Docker.
- **Вне скоупа:** `agy-tg` сфокусирован на Google Antigravity (`agy acp`) в Telegram. Мультиагентный Go-комбайн со встроенным Web UI, split-egress прокси и Git-синхронизацией готовится к публикации в рамках [Fornax Project](https://github.com/FornaxProject) (*Fornax*, скоро).

---

## Верификация релизов (Supply Chain)

Каждый тегованный релиз на GitHub публикуется с `SHA256SUMS.txt`, подписями Keyless Sigstore Cosign (`.bundle`), SPDX SBOM (`.spdx.json`) и SLSA Build Provenance:

```bash
sha256sum -c SHA256SUMS.txt --ignore-missing
gh attestation verify agy_tg-*.whl --repo FornaxProject/agy-tg
```

## Участие и безопасность

- Проверки качества: `task check` (`ruff`, `mypy --strict`, smoke конфигов, `pytest` включая `test_i18n_parity`) и `task ci` (`gitleaks` + `uv lock --check` + `task check`).
- Добавление нового языка — один TOML-файл в `src/agy_tg/locales/`, проходящий `test_i18n_parity`.
- См. [CONTRIBUTING.md](CONTRIBUTING.md) и [SECURITY.md](SECURITY.md).

## Лицензия

Распространяется под лицензией **GNU Affero General Public License v3.0 (`AGPL-3.0-only`)**. Полный текст см. в [LICENSE](LICENSE).
