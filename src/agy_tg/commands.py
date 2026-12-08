"""Project discovery, workspace labels, and help text for agy-tg."""

from __future__ import annotations

import contextlib
from pathlib import Path

from agy_tg.tg_kit.client import TelegramApiError, TelegramClient

PROJECT_GROUPS: tuple[str, ...] = ("home", "infra", "oss", "dev", "biz")

OWNER_COMMANDS: tuple[dict[str, str], ...] = (
    {"command": "start", "description": "Главное меню"},
    {"command": "chat", "description": "Просто чат без проекта"},
    {"command": "blank", "description": "Создать проект-бланк"},
    {"command": "new", "description": "Новая сессия и выбор проекта"},
    {"command": "sessions", "description": "Список и переключение сессий"},
    {"command": "artifacts", "description": "Артефакты и файлы сессии"},
    {"command": "model", "description": "Выбор модели"},
    {"command": "effort", "description": "Уровень мышления"},
    {"command": "quota", "description": "Остатки квот и сброс"},
    {"command": "access", "description": "Доступ, гости и OAuth"},
    {"command": "cancel", "description": "Остановить текущий ход"},
    {"command": "close", "description": "Закрыть сессию топика"},
)

GUEST_HELP_HTML = """💬 <b>AI-ассистент</b>

Просто напишите вопрос или отправьте фото/документ в чат.

<b>Команды:</b>
• /start — главное меню
• /chat — начать новый диалог
• /sessions — переключение между вашими диалогами
• /artifacts — созданные файлы и артефакты
• /cancel — остановить текущий ответ
• /close — закрыть текущий диалог (останется в истории)"""

HELP_HTML = """🚀 <b>Antigravity · агент</b>

Управление — через <b>нижнюю панель</b> и <b>меню /start</b> (1 топик = 1 независимая сессия).
Режим: <b>Turbo (без sandbox)</b> + строгое соблюдение <b>RULE_ZERO</b>.

<b>Команды (если удобнее текстом):</b>
• /start — главное меню и быстрая панель
• /chat — просто чат без привязки к проекту
• /blank — мастер «Проект-бланк» с референсами
• /new <code>[проект] [ref:ориентир]</code> — выбор или смена проекта
• /sessions — последние сессии и переключение
• /artifacts — артефакты и файлы текущей сессии
• /model · /effort — модель и уровень мышления
• /quota — остатки квот и сброс
• /cancel — остановить текущий ход
• /close — закрыть сессию топика

<i>Можно отправлять фото (в том числе файлом без сжатия), PDF/документы
и слэш-команды агента (/plan, /fix); /start агенту — кнопкой в меню.</i>"""


def discover_projects(projects_root: Path) -> list[str]:
    """Discover workspaces under projects_root (supports flat repos and 1-level group folders)."""
    if not projects_root.is_dir():
        return []
    items: list[str] = []
    for child in sorted(projects_root.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        if (child / ".git").exists():
            items.append(child.name)
            continue
        sub_dirs = [
            sub for sub in sorted(child.iterdir()) if sub.is_dir() and not sub.name.startswith(".")
        ]
        if sub_dirs:
            for sub in sub_dirs:
                items.append(f"{child.name}/{sub.name}")
        else:
            items.append(child.name)
    return items


def label_cwd(projects_root: Path, cwd: str) -> str:
    """Format a workspace path relative to projects_root when possible."""
    root_str = str(projects_root)
    if cwd.startswith(root_str + "/"):
        return cwd[len(root_str) + 1 :]
    return Path(cwd).name or cwd


async def sync_owner_commands(tg: TelegramClient, owner_id: int | None) -> None:
    """Register the full admin slash menu for owner DM and supergroups only."""
    cmds = list(OWNER_COMMANDS)
    if owner_id is not None and owner_id > 0:
        with contextlib.suppress(TelegramApiError):
            await tg.call_method(
                "setMyCommands",
                {"commands": cmds, "scope": {"type": "chat", "chat_id": owner_id}},
            )
    with contextlib.suppress(TelegramApiError):
        await tg.call_method(
            "setMyCommands",
            {"commands": cmds, "scope": {"type": "all_group_chats"}},
        )
