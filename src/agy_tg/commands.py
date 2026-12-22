"""Project discovery, workspace labels, and help text for agy-tg."""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from pathlib import Path

from agy_tg.i18n import t
from agy_tg.tg_kit.client import TelegramApiError, TelegramClient

PROJECT_GROUPS: tuple[str, ...] = ()

_OWNER_COMMAND_NAMES: tuple[str, ...] = (
    "start",
    "status",
    "chat",
    "blank",
    "new",
    "sessions",
    "artifacts",
    "model",
    "effort",
    "quota",
    "host",
    "access",
    "cancel",
    "close",
)


_GUEST_COMMAND_NAMES: tuple[str, ...] = (
    "start",
    "chat",
    "sessions",
    "artifacts",
    "quota",
    "cancel",
    "close",
)


def owner_commands(locale: str = "en") -> list[dict[str, str]]:
    """Build localized Telegram slash command list for the bot owner."""
    return [
        {"command": name, "description": t(f"commands.cmd_{name}", locale=locale)}
        for name in _OWNER_COMMAND_NAMES
    ]


def guest_commands(locale: str = "en") -> list[dict[str, str]]:
    """Build localized Telegram slash command list for an authorized guest DM."""
    return [
        {"command": name, "description": t(f"commands.cmd_{name}", locale=locale)}
        for name in _GUEST_COMMAND_NAMES
    ]


def help_html(*, is_guest: bool = False, locale: str = "en") -> str:
    """Return localized HTML help message for owner or guest."""
    return t("commands.guest_help" if is_guest else "commands.owner_help", locale=locale)


OWNER_COMMANDS: tuple[dict[str, str], ...] = tuple(owner_commands("en"))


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


def discover_project_groups(projects: Sequence[str]) -> list[str]:
    """Return sorted unique top-level group folder names present in `projects`."""
    return sorted({rel.split("/", 1)[0] for rel in projects if "/" in rel})


def label_cwd(projects_root: Path, cwd: str) -> str:
    """Format a workspace path relative to projects_root when possible."""
    root_str = str(projects_root)
    if cwd.startswith(root_str + "/"):
        return cwd[len(root_str) + 1 :]
    return Path(cwd).name or cwd


async def clear_default_commands(tg: TelegramClient) -> None:
    """Clear public default-scope slash commands so unauthenticated users see an empty menu."""
    with contextlib.suppress(TelegramApiError):
        await tg.call_method("deleteMyCommands", {})


async def sync_guest_commands(tg: TelegramClient, user_id: int, *, locale: str = "en") -> None:
    """Register the guest slash menu strictly for a single authorized guest DM."""
    if user_id <= 0:
        return
    with contextlib.suppress(TelegramApiError):
        await tg.call_method(
            "setMyCommands",
            {
                "commands": guest_commands(locale),
                "scope": {"type": "chat", "chat_id": user_id},
            },
        )


async def clear_user_commands(tg: TelegramClient, user_id: int) -> None:
    """Remove per-chat slash menu for a revoked/banned user."""
    if user_id <= 0:
        return
    with contextlib.suppress(TelegramApiError):
        await tg.call_method(
            "deleteMyCommands",
            {"scope": {"type": "chat", "chat_id": user_id}},
        )


async def sync_owner_commands(
    tg: TelegramClient, owner_id: int | None, *, locale: str = "en"
) -> None:
    """Register the full admin slash menu for owner DM and supergroups only."""
    cmds = owner_commands(locale)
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
