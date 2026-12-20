"""Hermetic tests for remote SSH PATH, remote OAuth, auth alert routing, and hosts hot-reload."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.admin_ui import CB_ADMIN, render_auth_alert, render_oauth_menu
from agy_tg.auth import AuthManager
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.host_types import HostConfig, HostHealth
from agy_tg.local_transport import LocalTransport
from agy_tg.remote_fs_script import REMOTE_FS_SCRIPT
from agy_tg.ssh_argv import REMOTE_PATH_PREFIX
from agy_tg.ssh_transport import SshTransport
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.ui_hosts import CB_HOST
from agy_tg.user_store import UserStore


def _run_remote_helper(payload: dict[str, Any]) -> dict[str, Any]:
    cp = subprocess.run(
        [sys.executable, "-c", REMOTE_FS_SCRIPT],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(cp.stdout)
    assert isinstance(out, dict)
    return out


def test_ssh_remote_path_and_oauth_helper_ops(tmp_path: Path) -> None:
    cfg = HostConfig(
        host_id="macbook",
        kind="ssh",
        label="MacBook Pro",
        ssh_target="macbook",
        agy_bin="/opt/homebrew/bin/agy",
    )
    tr = SshTransport(cfg)
    assert REMOTE_PATH_PREFIX in tr.acp_command()[-1]
    assert "/opt/homebrew/bin/agy acp --login" in tr.oauth_login_command()[-1]
    assert REMOTE_PATH_PREFIX in tr.oauth_login_command()[-1]

    brain = tmp_path / ".gemini" / "antigravity-cli" / "brain"
    brain.mkdir(parents=True)
    st0 = _run_remote_helper({"op": "oauth_status", "brain_root": str(brain)})
    assert st0 == {"ok": True, "authenticated": False}

    tok = brain.parent / "antigravity-oauth-token"
    tok.write_text("secret-token", encoding="utf-8")
    st1 = _run_remote_helper({"op": "oauth_status", "brain_root": str(brain)})
    assert st1 == {"ok": True, "authenticated": True}
    assert "secret-token" not in json.dumps(st1)

    lo = _run_remote_helper({"op": "oauth_logout", "brain_root": str(brain)})
    assert lo == {"ok": True}
    assert not tok.exists()


def test_remote_oauth_ui_and_fixed_auth_alert() -> None:
    txt, kb = render_oauth_menu(
        admin_ok=True,
        guest_ok=False,
        guest_enabled=False,
        remote_hosts=[("macbook", "MacBook Pro", False)],
        locale="en",
    )
    assert "MacBook Pro" in txt and "macbook" in txt
    cbs = [b.get("callback_data", "") for row in kb["inline_keyboard"] for b in row]
    assert CB_ADMIN.encode("hlogin", "macbook") in cbs
    assert CB_ADMIN.encode("hlogout", "macbook") in cbs

    alert_txt, alert_kb = render_auth_alert("admin:macbook", host_label="MacBook Pro", locale="en")
    assert "MacBook Pro" in alert_txt
    assert "Guest" not in alert_txt
    assert alert_kb["inline_keyboard"][0][0]["callback_data"] == CB_ADMIN.encode(
        "hlogin", "macbook"
    )


class _StubRemoteTransport(LocalTransport):
    """In-memory remote transport stub for deterministic hot-reload testing."""

    def __init__(self, cfg: HostConfig) -> None:
        super().__init__(cfg)
        self._cfg = cfg

    @property
    def is_local(self) -> bool:
        return False

    async def check_health(self) -> HostHealth:
        return HostHealth(online=True, latency_ms=2.0, agy_version="1.6.1")


@pytest.mark.asyncio
async def test_hosts_hot_reload_protects_active_turns_and_handles_bad_toml(tmp_path: Path) -> None:
    hosts_file = tmp_path / "hosts.toml"
    hosts_file.write_text(
        '[hosts.local]\nlabel = "Main"\n\n'
        '[hosts.box1]\nkind = "ssh"\nlabel = "Box 1"\nssh_target = "box1"\nenabled = true\n',
        encoding="utf-8",
    )
    hosts_file.chmod(0o600)
    calls: list[tuple[str, dict[str, Any]]] = []

    def tg_handler(req: httpx.Request) -> httpx.Response:
        method = req.url.path.rsplit("/", 1)[-1]
        body = json.loads(req.content.decode("utf-8")) if req.content else {}
        calls.append((method, body))
        res: Any = {"message_id": 11} if method in ("sendMessage", "editMessageText") else True
        return httpx.Response(200, json={"ok": True, "result": res})

    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=100,
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
        hosts_file=hosts_file,
    )
    store = SessionStore(cfg.db_path)
    auth = AuthManager(settings=cfg, store=store, user_store=UserStore(store.conn))
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(tg_handler)) as http,
        TelegramClient(cfg.bot_token, http_client=http) as tg,
    ):
        ctrl = BridgeController(
            settings=cfg,
            client=tg,
            acp=AcpClient("agy"),
            store=store,
            policy=AccessPolicy(allowed_user_ids=frozenset({100}), admin_user_ids=frozenset({100})),
            auth=auth,
            ssh_transport_factory=lambda hc: _StubRemoteTransport(hc),
        )
        assert [b.host_id for b in ctrl.hosts.all_hosts()] == ["local", "box1"]

        # 1. Add box2 + remove box1 while box1 has an active turn -> box1 deferred, box2 added
        hosts_file.write_text(
            '[hosts.local]\nlabel = "Main"\n\n'
            '[hosts.box2]\nkind = "ssh"\nlabel = "Box 2"\nssh_target = "box2"\nenabled = true\n',
            encoding="utf-8",
        )
        busy = asyncio.create_task(asyncio.sleep(10))
        ctrl._active_turns[(100, 0, "sid-b1")] = busy
        ctrl._active_turn_hosts[(100, 0, "sid-b1")] = "box1"
        try:
            rep = await ctrl.reload_hosts()
            assert rep.ok is True
            assert rep.added == ("box2",)
            assert rep.deferred == ("box1",)
            assert ctrl.hosts.get("box1") is not None
            assert ctrl.hosts.get("box2") is not None
        finally:
            busy.cancel()
            ctrl._active_turns.clear()
            ctrl._active_turn_hosts.clear()

        # 2. Reload via Telegram CB_HOST callback once box1 is idle -> box1 removed cleanly
        await ctrl.handle_update(
            {
                "callback_query": {
                    "id": "cb-rel",
                    "from": {"id": 100},
                    "data": CB_HOST.encode("reload", "menu"),
                    "message": {"message_id": 5, "chat": {"id": 100}},
                }
            }
        )
        assert ctrl.hosts.get("box1") is None
        assert ctrl.hosts.get("box2") is not None

        # 3. Invalid TOML fails closed without losing box2
        hosts_file.write_text("[[[broken toml", encoding="utf-8")
        bad = await ctrl.reload_hosts()
        assert bad.ok is False and bad.error
        assert ctrl.hosts.get("box2") is not None
    store.close()
