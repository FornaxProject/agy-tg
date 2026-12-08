"""Idempotent Telegram bot-profile applier."""

from __future__ import annotations

import asyncio
import hashlib
import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog
from pydantic import BaseModel, Field

from agy_tg.tg_kit.client import TelegramApiError, TelegramClient

log = structlog.get_logger(__name__)


class BotCommandSpec(BaseModel):
    """One slash command entry (bot-identity: description <= 32 chars)."""

    command: str = Field(min_length=1, max_length=32)
    description: str = Field(min_length=1, max_length=32)


class BotProfile(BaseModel):
    """Declarative Telegram bot profile loaded from .toml."""

    name: str = Field(min_length=1, max_length=64)
    short_description: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=512)
    avatar: str | None = None
    commands: tuple[BotCommandSpec, ...] = ()
    admin_commands: tuple[BotCommandSpec, ...] = ()


@dataclass
class ProfileReport:
    """Summary of fields changed, unchanged, skipped, or failed during profile sync."""

    changed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


def load_bot_profile(path: Path) -> BotProfile:
    """Load and validate a bot profile from TOML (.toml)."""
    raw_text = path.read_text(encoding="utf-8")
    if path.suffix.lower() != ".toml":
        raise ValueError(f"Unsupported bot profile format: {path.suffix!r} (use .toml)")
    data = tomllib.loads(raw_text)
    if not isinstance(data, dict):
        raise ValueError(f"Bot profile {path} must deserialize to a mapping")
    return BotProfile.model_validate(data)


def _cmd_dicts(cmds: tuple[BotCommandSpec, ...]) -> list[dict[str, str]]:
    return [{"command": c.command, "description": c.description} for c in cmds]


def _normalize_remote_cmds(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        return []
    return [
        {
            "command": str(item.get("command", "")),
            "description": str(item.get("description", "")),
        }
        for item in raw
        if isinstance(item, dict)
    ]


async def _sync_field(
    client: TelegramClient,
    report: ProfileReport,
    *,
    key: str,
    getter: str,
    result_field: str,
    setter: str,
    setter_field: str,
    desired: str,
) -> None:
    try:
        current = await client.call_method(getter, {})
        current_val = current.get(result_field) if isinstance(current, dict) else None
        if current_val == desired:
            report.unchanged.append(key)
            return
        await client.call_method(setter, {setter_field: desired})
        report.changed.append(key)
    except TelegramApiError as exc:
        log.warning("bot_profile_field_failed", key=key, error=str(exc))
        report.failed.append(key)


async def _sync_commands(
    client: TelegramClient,
    report: ProfileReport,
    *,
    key: str,
    desired: list[dict[str, str]],
    scope: dict[str, Any] | None = None,
) -> None:
    try:
        get_payload: dict[str, Any] = {"scope": scope} if scope else {}
        current = await client.call_method("getMyCommands", get_payload)
        if _normalize_remote_cmds(current) == desired:
            report.unchanged.append(key)
            return
        set_payload: dict[str, Any] = {"commands": desired}
        if scope:
            set_payload["scope"] = scope
        await client.call_method("setMyCommands", set_payload)
        report.changed.append(key)
    except TelegramApiError as exc:
        log.warning("bot_profile_commands_failed", key=key, error=str(exc))
        report.failed.append(key)


def _read_avatar_and_state(
    avatar_path: Path, state_path: Path | None
) -> tuple[bytes | None, str | None, str | None]:
    if not avatar_path.is_file():
        return None, None, None
    data = avatar_path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    prev_hash: str | None = None
    if state_path is not None and state_path.is_file():
        try:
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(saved, dict) and isinstance(saved.get("avatar_sha256"), str):
                prev_hash = saved["avatar_sha256"]
        except (OSError, ValueError):
            prev_hash = None
    return data, digest, prev_hash


def _write_avatar_state(state_path: Path, digest: str) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps({"avatar_sha256": digest}, indent=2) + "\n",
        encoding="utf-8",
    )


async def _sync_avatar(
    client: TelegramClient,
    report: ProfileReport,
    *,
    avatar_path: Path | None,
    state_path: Path | None,
) -> None:
    if avatar_path is None:
        report.skipped.append("avatar")
        return
    data, digest, prev_hash = await asyncio.to_thread(
        _read_avatar_and_state, avatar_path, state_path
    )
    if data is None or digest is None:
        report.skipped.append("avatar")
        return
    if prev_hash == digest:
        report.unchanged.append("avatar")
        return
    photo_spec = json.dumps({"type": "static", "photo": "attach://avatar"})
    try:
        await client.upload_file(
            "setMyProfilePhoto",
            form_data={"photo": photo_spec},
            files={"avatar": (avatar_path.name, data, "image/jpeg")},
        )
        if state_path is not None:
            await asyncio.to_thread(_write_avatar_state, state_path, digest)
        report.changed.append("avatar")
    except TelegramApiError as exc:
        log.warning("bot_profile_avatar_failed", error=str(exc))
        report.failed.append("avatar")


async def apply_bot_profile(
    client: TelegramClient,
    profile: BotProfile,
    *,
    admin_chat_id: int | None = None,
    avatar_path: Path | None = None,
    state_path: Path | None = None,
) -> ProfileReport:
    """Idempotently sync bot name, descriptions, commands, and optional avatar."""
    report = ProfileReport()
    await _sync_field(
        client,
        report,
        key="name",
        getter="getMyName",
        result_field="name",
        setter="setMyName",
        setter_field="name",
        desired=profile.name,
    )
    await _sync_field(
        client,
        report,
        key="short_description",
        getter="getMyShortDescription",
        result_field="short_description",
        setter="setMyShortDescription",
        setter_field="short_description",
        desired=profile.short_description,
    )
    await _sync_field(
        client,
        report,
        key="description",
        getter="getMyDescription",
        result_field="description",
        setter="setMyDescription",
        setter_field="description",
        desired=profile.description,
    )
    if profile.commands:
        await _sync_commands(client, report, key="commands", desired=_cmd_dicts(profile.commands))
    else:
        report.skipped.append("commands")

    if profile.admin_commands and admin_chat_id is not None:
        await _sync_commands(
            client,
            report,
            key="admin_commands",
            desired=_cmd_dicts(profile.admin_commands),
            scope={"type": "chat", "chat_id": admin_chat_id},
        )
    else:
        report.skipped.append("admin_commands")

    await _sync_avatar(client, report, avatar_path=avatar_path, state_path=state_path)
    return report
