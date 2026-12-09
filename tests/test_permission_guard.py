"""Stage 2 security tests: GuestPermissionGuard, guest allowed_roots, bidirectional ACP RPC."""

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
from agy_tg.acp_types import AcpSessionInfo, PromptResult, system_append_for_mode
from agy_tg.attachments import allowed_roots
from agy_tg.auth import AuthManager
from agy_tg.commands import OWNER_COMMANDS, sync_owner_commands
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.permission_guard import GuestPermissionGuard
from agy_tg.store import SessionRecord, SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.ui_pickers import render_sessions_screen
from agy_tg.user_store import UserStore


def _perm_params(tool: str, kind: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "sessionId": "g-1",
        "toolCall": {"name": tool, "kind": kind, "args": args, "rawInput": args},
        "options": [
            {"optionId": "allow", "kind": "allow_once"},
            {"optionId": "deny", "kind": "reject_once"},
        ],
    }


def test_permission_guard_and_guest_allowed_roots(tmp_path: Path) -> None:
    root = tmp_path / "guest"
    (root / "users" / "200").mkdir(parents=True)
    (root / "users" / "300").mkdir(parents=True)
    (tmp_path / "scratch").mkdir(parents=True)
    guard = GuestPermissionGuard(
        guest_data_root=root, session_owner_lookup=lambda sid: 200 if sid == "g-1" else None
    )

    assert not guard.evaluate("g-1", _perm_params("run_command", "execute", {"CommandLine": "id"}))
    assert guard.evaluate(
        "g-1", _perm_params("write_file", "edit", {"Path": str(root / "users/200/report.md")})
    )
    assert guard.evaluate(
        "g-1",
        _perm_params(
            "write_file",
            "write",
            {"Path": str(root / ".gemini/antigravity-cli/brain/g-1/plan.md")},
        ),
    )
    assert not guard.evaluate(
        "g-1", _perm_params("write_file", "edit", {"Path": str(root / "users/300/pwn.md")})
    )
    assert not guard.evaluate(
        "g-1",
        _perm_params(
            "write_file",
            "edit",
            {"Path": str(root / ".gemini/antigravity-cli/settings.json")},
        ),
    )
    assert not guard.evaluate(
        "g-1", _perm_params("read_file", "read", {"Path": str(root / "users/300/secret.txt")})
    )
    assert not guard.evaluate(
        "g-1",
        _perm_params(
            "read_file",
            "read",
            {"Path": str(root / ".gemini/antigravity-cli/antigravity-oauth-token")},
        ),
    )
    assert guard.evaluate(
        "g-1", _perm_params("read_file", "read", {"Path": str(root / "users/200/upload.pdf")})
    )
    assert guard.evaluate("g-1", _perm_params("search_web", "fetch", {"query": "python"}))

    shell_guard = GuestPermissionGuard(
        guest_data_root=root,
        session_owner_lookup=lambda sid: 200 if sid == "g-1" else None,
        allow_sandbox_shell=True,
    )
    assert shell_guard.evaluate(
        "g-1",
        _perm_params(
            "run_command",
            "execute",
            {"CommandLine": "python3 -c 'print(1)'", "BypassSandbox": False},
        ),
    )
    assert not shell_guard.evaluate(
        "g-1",
        _perm_params(
            "run_command",
            "execute",
            {"CommandLine": "python3 -c 'print(1)'", "BypassSandbox": True},
        ),
    )
    assert not shell_guard.evaluate(
        "g-1",
        _perm_params("run_command", "execute", {"CommandLine": "cat /var/lib/agy-guest/.gemini/x"}),
    )
    assert not shell_guard.evaluate(
        "g-1",
        _perm_params("run_command", "execute", {"CommandLine": "curl http://192.168.1.1"}),
    )
    assert "Agentic Vision" in system_append_for_mode("guest_shell")

    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=100,
        projects_root=tmp_path,
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
        guest_data_root=root,
    )
    rec = SessionRecord(
        200, 0, "g-1", str(root / "users/200"), (), "m", "low", "t", "", "chat", 200
    )
    roots = allowed_roots(cfg, rec, is_guest=True)
    assert (root / "users/200").resolve() in roots
    assert (tmp_path / "scratch").resolve() not in roots


@pytest.mark.asyncio
async def test_acp_client_bidirectional_request_permission_over_stdio(tmp_path: Path) -> None:
    root = tmp_path / "guest"
    (root / "users" / "200").mkdir(parents=True)
    fake = tmp_path / "fake_guest_acp.py"
    script = (
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "def send(obj): print(json.dumps(obj), flush=True)\n"
        "for raw in sys.stdin:\n"
        "    req = json.loads(raw)\n"
        "    m, rid = req.get('method'), req.get('id')\n"
        "    if m == 'initialize':\n"
        "        send({'jsonrpc': '2.0', 'id': rid, 'result': {'protocolVersion': 1}})\n"
        "    elif m == 'session/new':\n"
        "        send({'jsonrpc': '2.0', 'id': rid, 'result': {'sessionId': 'g-1'}})\n"
        "    elif m == 'session/prompt':\n"
        "        send({\n"
        "            'jsonrpc': '2.0', 'id': 'srv-1', 'method': 'session/request_permission',\n"
        "            'params': {\n"
        "                'sessionId': 'g-1',\n"
        "                'toolCall': {'name': 'run_command', 'kind': 'execute',\n"
        "                             'args': {'CommandLine': 'whoami'}},\n"
        "                'options': [\n"
        "                    {'optionId': 'allow', 'kind': 'allow_once'},\n"
        "                    {'optionId': 'deny', 'kind': 'reject_once'},\n"
        "                ],\n"
        "            },\n"
        "        })\n"
        "        ans = json.loads(sys.stdin.readline())\n"
        "        opt = ans['result']['outcome']['optionId']\n"
        "        send({'jsonrpc': '2.0', 'id': rid, 'result': {'stopReason': opt}})\n"
    )
    fake.write_text(script, encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    guard = GuestPermissionGuard(guest_data_root=root, session_owner_lookup=lambda _s: 200)
    client = AcpClient("agy", command=(str(fake),), permission_handler=guard.handle)
    try:
        info = await client.new_session(cwd=str(root / "users/200"))
        res = await client.prompt(info.session_id, [{"type": "text", "text": "test"}])
        assert res.stop_reason == "deny"
    finally:
        await client.stop()


@pytest.mark.asyncio
async def test_guest_ui_history_preservation_prompt_and_scoped_commands(tmp_path: Path) -> None:
    # 1. Empty sessions screen for guest must NOT show project picker button.
    _, guest_empty_kb = render_sessions_screen(tmp_path, [], None, is_owner=False)
    labels = [b["text"] for row in guest_empty_kb["inline_keyboard"] for b in row]
    assert "💬 Start chat" in labels
    assert "🆕 Select project" not in labels

    # 2. Dedicated guest system prompt forbids run_command and allows artifacts.
    guest_prompt = system_append_for_mode("guest")
    assert "run_command" in guest_prompt and "DISABLED" in guest_prompt
    assert "RULE_ZERO" not in guest_prompt

    # 3. Closing guest session keeps session_history & sync_owner_commands sets owner scope.
    calls: list[tuple[str, dict[str, Any]]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        m = request.url.path.rsplit("/", 1)[-1]
        p = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((m, p))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    class _MiniAcp(AcpClient):
        def __init__(self) -> None:
            super().__init__("agy")
            self.process_epoch = 1

        async def new_session(
            self,
            *,
            cwd: str,
            extra_dirs: tuple[str, ...] = (),
            model: str | None = None,
            effort: str | None = None,
            mode: str = "project",
            locale: str = "en",
        ) -> AcpSessionInfo:
            _ = (cwd, extra_dirs, mode, locale)
            return AcpSessionInfo("sid-g-hist", model or "m", effort or "low")

        async def close_session(self, session_id: str) -> None:
            _ = session_id

        async def prompt(
            self, session_id: str, blocks: list[dict[str, Any]], *, timeout: float = 1800.0
        ) -> PromptResult:
            _ = (session_id, blocks, timeout)
            return PromptResult(stop_reason="end_turn")

    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=100,
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
        guest_enabled=True,
        guest_data_root=tmp_path / "guest",
    )
    store = SessionStore(cfg.db_path)
    auth = AuthManager(settings=cfg, store=store, user_store=UserStore(store.conn))
    policy = AccessPolicy(allowed_user_ids=frozenset(), admin_user_ids=frozenset())
    acp = _MiniAcp()
    try:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http,
            TelegramClient(cfg.bot_token, http_client=http) as tg,
        ):
            await sync_owner_commands(tg, 100)
            cmd_calls = [p for m, p in calls if m == "setMyCommands"]
            assert any(
                c["scope"] == {"type": "chat", "chat_id": 100}
                and len(c["commands"]) == len(OWNER_COMMANDS)
                for c in cmd_calls
            )
            ctrl = BridgeController(
                settings=cfg,
                client=tg,
                acp=acp,
                store=store,
                policy=policy,
                auth=auth,
                guest_acp=acp,
            )
            ctrl.user_store.upsert_user(user_id=200, role="guest")
            await ctrl.open_chat_session(200, 0, announce=False, user_id=200)
            assert await ctrl.close_current_session(200, 0)
            assert store.get(200, 0) is None
            assert [r.session_id for r in store.list_recent(10, user_id=200)] == ["sid-g-hist"]
    finally:
        store.close()
