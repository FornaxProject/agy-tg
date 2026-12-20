"""Hermetic tests for P0 UX fixes: dynamic groups, guest invite guard, host mismatch, and init."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.admin_ui import CB_ADMIN
from agy_tg.auth import AuthManager
from agy_tg.cli import render_systemd_unit, run_cli
from agy_tg.commands import discover_project_groups, help_html
from agy_tg.config import Settings, default_agy_bin
from agy_tg.handlers import BridgeController
from agy_tg.init_wizard import run_init_wizard
from agy_tg.project_blank import ProjectDraft, scaffold_project
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.ui_blank import render_blank_refs_picker, render_blank_wizard
from agy_tg.ui_menus import render_main_menu
from agy_tg.user_store import UserStore


def test_dynamic_groups_root_scaffold_and_clean_help(tmp_path: Path) -> None:
    projects = ["work/api", "clients/portal", "standalone"]
    groups = discover_project_groups(projects)
    assert groups == ["clients", "work"]

    draft = ProjectDraft(group="", slug="my-app")
    txt, kb = render_blank_wizard(draft, groups=groups, locale="en")
    assert "<code>my-app</code>" in txt
    flat = [b["text"] for row in kb["inline_keyboard"] for b in row]
    assert any("clients" in x for x in flat) and any("work" in x for x in flat)
    assert not any("biz" in x or "infra" in x for x in flat)

    _, ref_kb = render_blank_refs_picker(projects, set(), locale="en")
    ref_btns = [b["text"] for row in ref_kb["inline_keyboard"] for b in row]
    assert any("clients" in x for x in ref_btns) and any("work" in x for x in ref_btns)

    assert "RULE_ZERO" not in help_html(is_guest=False, locale="en")
    assert "RULE_ZERO" not in help_html(is_guest=False, locale="ru")
    assert "Turbo" not in help_html(is_guest=False, locale="en")


@pytest.mark.asyncio
async def test_scaffold_project_supports_root_directory(tmp_path: Path) -> None:
    created = await scaffold_project(tmp_path, ProjectDraft(group="", slug="flat-repo"))
    assert created == tmp_path / "flat-repo"
    assert (created / ".git").is_dir()


def test_main_menu_surfaces_host_mismatch_and_switch_button(tmp_path: Path) -> None:
    from agy_tg.store import SessionRecord

    rec = SessionRecord(
        chat_id=100,
        thread_id=0,
        session_id="sid-1",
        cwd=str(tmp_path / "demo"),
        extra_dirs=(),
        model="gemini-4-neon",
        effort="high",
        title="demo",
        updated_at="2026-12-20T00:00:00Z",
        mode="project",
        user_id=100,
        host_id="local",
    )
    text, kb = render_main_menu(
        projects_root=tmp_path,
        rec=rec,
        models=[],
        is_busy=False,
        thread_id=0,
        host_label="Main Server",
        next_host_label="Laptop WSL",
        host_cb="h:menu",
        locale="en",
    )
    assert "Main Server" in text and "Laptop WSL" in text
    assert any(
        b.get("callback_data") == "n:chat" and "Laptop WSL" in b["text"]
        for row in kb["inline_keyboard"]
        for b in row
    )


@pytest.mark.asyncio
async def test_invite_button_blocked_when_guest_disabled(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        method = req.url.path.rsplit("/", 1)[-1]
        body = json.loads(req.content.decode("utf-8")) if req.content else {}
        calls.append((method, body))
        return httpx.Response(200, json={"ok": True, "result": True})

    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=100,
        guest_enabled=False,
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
    )
    store = SessionStore(cfg.db_path)
    auth = AuthManager(settings=cfg, store=store, user_store=UserStore(store.conn))
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http,
        TelegramClient(cfg.bot_token, http_client=http) as tg,
    ):
        ctrl = BridgeController(
            settings=cfg,
            client=tg,
            acp=AcpClient("agy"),
            store=store,
            policy=AccessPolicy(allowed_user_ids=frozenset({100}), admin_user_ids=frozenset({100})),
            auth=auth,
        )
        await ctrl.handle_update(
            {
                "callback_query": {
                    "id": "cb-inv",
                    "from": {"id": 100},
                    "data": CB_ADMIN.encode("inv"),
                    "message": {"message_id": 1, "chat": {"id": 100}},
                }
            }
        )
    store.close()
    assert any(
        m == "answerCallbackQuery"
        and p.get("show_alert") is True
        and "AGY_TG_GUEST_ENABLED=false" in str(p.get("text", ""))
        for m, p in calls
    )
    assert not any(m == "sendMessage" for m, _ in calls)


def test_init_wizard_path_resolution_and_systemd_uv_exec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "agy_tg.config.shutil.which",
        lambda name: "/opt/homebrew/bin/agy" if name == "agy" else None,
    )
    assert default_agy_bin() == "/opt/homebrew/bin/agy"

    unit = render_systemd_unit(tmp_path, uv_bin="/custom/bin/uv")
    assert "ExecStart=/custom/bin/uv run --directory" in unit
    assert "PATH=/custom/bin:" in unit

    env_path = tmp_path / "cfg" / "env"
    ok, msg, saved = run_init_wizard(
        env_path=env_path,
        bot_token="999:secret-token",
        locale="ru",
        timezone="Europe/Moscow",
        projects_root=str(tmp_path / "ws"),
        agy_bin="/opt/homebrew/bin/agy",
        non_interactive=True,
    )
    assert ok is True and saved == env_path
    assert "secret-token" not in msg
    assert (os.stat(env_path).st_mode & 0o777) == 0o600
    raw = env_path.read_text(encoding="utf-8")
    assert "AGY_TG_BOT_TOKEN=999:secret-token" in raw
    assert "AGY_TG_LOCALE=ru" in raw
    assert "AGY_TG_AGY_BIN=/opt/homebrew/bin/agy" in raw

    # CLI non-interactive overwrite protection without --force
    rc_dup = run_cli(
        [
            "init",
            "--env-path",
            str(env_path),
            "--token",
            "999:other",
            "--non-interactive",
            "--skip-doctor",
        ]
    )
    assert rc_dup == 1
    assert "already exists" in capsys.readouterr().err
