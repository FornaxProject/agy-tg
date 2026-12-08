"""Stage 3 tests: in-bot Google OAuth login, deleteMessage hygiene, logout, cancel, auth alerts."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import AcpError
from agy_tg.admin_ui import CB_ADMIN
from agy_tg.app import _configure_logging
from agy_tg.auth import AuthManager
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.oauth_flow import OAuthLoginManager, is_auth_error
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.user_store import UserStore


class _LifecycleAcp(AcpClient):
    """Minimal ACP double counting start/stop restarts."""

    def __init__(self) -> None:
        super().__init__("agy")
        self.started = 0
        self.stopped = 0

    async def start(self) -> None:
        self.started += 1
        self.process_epoch += 1

    async def stop(self) -> None:
        self.stopped += 1


def _make_fake_login_script(tmp_path: Path, token_path: Path) -> Path:
    script = tmp_path / "fake_agy_login.py"
    script.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, sys\n"
        "print('Open this link in a browser to log in with Google:', flush=True)\n"
        "print('https://accounts.google.com/o/oauth2/auth?client_id=test&state=xyz', flush=True)\n"
        "line = sys.stdin.readline().strip()\n"
        "if '4/0SecretCodeXYZ123456' not in line:\n"
        "    sys.exit(2)\n"
        f"p = pathlib.Path({str(token_path)!r})\n"
        "p.parent.mkdir(parents=True, exist_ok=True)\n"
        "p.write_text('dummy-oauth-token', encoding='utf-8')\n"
        "print('Login succeeded', flush=True)\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


def _cb(uid: int, data: str) -> dict[str, Any]:
    return {
        "callback_query": {
            "id": f"cb-{uid}",
            "from": {"id": uid},
            "data": data,
            "message": {"message_id": 10, "chat": {"id": uid, "type": "private"}},
        }
    }


@pytest.mark.asyncio
async def test_in_bot_oauth_login_deletes_code_restarts_acp_and_never_logs_secret(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _configure_logging()
    token_path = tmp_path / "brain_parent" / "antigravity-oauth-token"
    login_script = _make_fake_login_script(tmp_path, token_path)
    calls: list[tuple[str, dict[str, Any]]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((method, payload))
        res: Any = {"message_id": len(calls)} if method == "sendMessage" else True
        return httpx.Response(200, json={"ok": True, "result": res})

    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=100,
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
        brain_root=tmp_path / "brain_parent" / "brain",
    )
    acp = _LifecycleAcp()
    oauth = OAuthLoginManager(
        cfg, admin_login_cmd=(str(login_script),), admin_token_path=token_path
    )
    store = SessionStore(cfg.db_path)
    auth = AuthManager(settings=cfg, store=store, user_store=UserStore(store.conn))
    policy = AccessPolicy(allowed_user_ids=frozenset(), admin_user_ids=frozenset())

    try:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http,
            TelegramClient(cfg.bot_token, http_client=http) as tg,
        ):
            ctrl = BridgeController(
                settings=cfg,
                client=tg,
                acp=acp,
                store=store,
                policy=policy,
                auth=auth,
                oauth=oauth,
            )
            assert not await oauth.profile_status("admin")
            await ctrl.handle_update(_cb(100, CB_ADMIN.encode("login", "admin")))
            assert oauth.is_active(100, 0)
            edits = [p for m, p in calls if m == "editMessageText"]
            assert any(
                "https://accounts.google.com/o/oauth2/auth" in json.dumps(e.get("reply_markup", {}))
                for e in edits
            )

            # Owner pastes redirect URL containing secret code -> message deleted immediately!
            await ctrl.handle_update(
                {
                    "message": {
                        "message_id": 999,
                        "from": {"id": 100},
                        "chat": {"id": 100, "type": "private"},
                        "text": "https://antigravity.google/oauth-callback?code=4/0SecretCodeXYZ123456&state=xyz",
                    }
                }
            )
            deleted_ids = [p["message_id"] for m, p in calls if m == "deleteMessage"]
            assert 999 in deleted_ids
            assert await oauth.profile_status("admin")
            assert acp.stopped == 1 and acp.started == 1
            assert "авторизован" in calls[-1][1]["text"]
            assert "SecretCodeXYZ123456" not in capsys.readouterr().out

            # Logout removes local token and stops ACP.
            await ctrl.handle_update(_cb(100, CB_ADMIN.encode("logout", "admin")))
            assert not await oauth.profile_status("admin")
            assert acp.stopped == 2
    finally:
        store.close()


@pytest.mark.asyncio
async def test_oauth_cancel_guest_denied_and_auth_error_alert(tmp_path: Path) -> None:
    token_path = tmp_path / "tok"
    login_script = _make_fake_login_script(tmp_path, token_path)
    calls: list[tuple[str, dict[str, Any]]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((method, payload))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=100,
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
    )
    oauth = OAuthLoginManager(
        cfg, admin_login_cmd=(str(login_script),), admin_token_path=token_path
    )
    store = SessionStore(cfg.db_path)
    auth = AuthManager(settings=cfg, store=store, user_store=UserStore(store.conn))
    policy = AccessPolicy(allowed_user_ids=frozenset(), admin_user_ids=frozenset())

    try:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http,
            TelegramClient(cfg.bot_token, http_client=http) as tg,
        ):
            ctrl = BridgeController(
                settings=cfg,
                client=tg,
                acp=_LifecycleAcp(),
                store=store,
                policy=policy,
                auth=auth,
                oauth=oauth,
            )
            ctrl.user_store.upsert_user(user_id=200, role="guest")
            await ctrl.handle_update(_cb(200, CB_ADMIN.encode("login", "admin")))
            assert not oauth.is_active(200, 0)

            await ctrl.handle_update(_cb(100, CB_ADMIN.encode("login", "admin")))
            assert oauth.is_active(100, 0)
            await ctrl.handle_update(_cb(100, CB_ADMIN.encode("auth_cancel")))
            assert not oauth.is_active(100, 0)

            assert is_auth_error(AcpError("401 Unauthorized: invalid_grant"))
            assert not is_auth_error(RuntimeError("network timeout"))
            await ctrl.notify_auth_error("guest")
            sent = [p for m, p in calls if m == "sendMessage"]
            assert sent[-1]["chat_id"] == 100
            assert CB_ADMIN.encode("login", "guest") in json.dumps(sent[-1]["reply_markup"])
    finally:
        store.close()
