"""Stage 1 RBAC tests: first-run claim, invite-only silent drop, ban, DM-only, anti-IDOR, models."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import AcpSessionInfo, ModelChoice, PromptResult
from agy_tg.admin_ui import CB_ADMIN
from agy_tg.auth import AuthManager, redact_sensitive_tokens
from agy_tg.commands import clear_default_commands, clear_user_commands, sync_guest_commands
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.ui_menus import CB_MODEL, CB_RESUME
from agy_tg.user_store import UserStore


class _FakeAcp(AcpClient):
    """In-memory ACP double recording sessions, model changes, closures, and prompts."""

    def __init__(self) -> None:
        super().__init__("agy")
        self.process_epoch = 1
        self.available_models = [
            ModelChoice("gemini-4-carbon", "Gemini 4 Carbon"),
            ModelChoice("claude-sonnet-5-5", "Claude Sonnet 5.5"),
        ]
        self.model_changes: list[tuple[str, str, str | None]] = []
        self.closed: list[str] = []
        self._seq = 0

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
        self._seq += 1
        return AcpSessionInfo(
            f"sid-{self._seq}",
            model or "gemini-4-carbon",
            effort or "low",
            models=list(self.available_models),
        )

    async def set_model(self, session_id: str, model_id: str, *, effort: str | None = None) -> None:
        self.model_changes.append((session_id, model_id, effort))

    async def close_session(self, session_id: str) -> None:
        self.closed.append(session_id)

    async def prompt(
        self, session_id: str, blocks: list[dict[str, Any]], *, timeout: float = 1800.0
    ) -> PromptResult:
        _ = (session_id, blocks, timeout)
        return PromptResult(stop_reason="end_turn", total_tokens=100)


@asynccontextmanager
async def _env(
    tmp_path: Path, *, owner_id: int | None = 100, guest_enabled: bool = True
) -> AsyncIterator[tuple[BridgeController, _FakeAcp, list[tuple[str, dict[str, Any]]]]]:
    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=owner_id,
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
        guest_enabled=guest_enabled,
        guest_data_root=tmp_path / "guest",
        status_edit_interval_sec=0.01,
    )
    calls: list[tuple[str, dict[str, Any]]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((method, payload))
        res: Any = {"message_id": len(calls)} if method == "sendMessage" else True
        return httpx.Response(200, json={"ok": True, "result": res})

    acp = _FakeAcp()
    store = SessionStore(cfg.db_path)
    auth = AuthManager(
        settings=cfg, store=store, user_store=UserStore(store.conn), bot_username="test_bot"
    )
    policy = AccessPolicy(allowed_user_ids=frozenset(), admin_user_ids=frozenset())

    async def _empty_q() -> list[Any]:
        return []

    try:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http,
            TelegramClient(cfg.bot_token, http_client=http) as tg,
        ):
            yield (
                BridgeController(
                    settings=cfg,
                    client=tg,
                    acp=acp,
                    store=store,
                    policy=policy,
                    auth=auth,
                    quota_fetcher=_empty_q,
                    guest_acp=acp,
                    guest_quota_fetcher=_empty_q,
                ),
                acp,
                calls,
            )
    finally:
        store.close()


def _dm(uid: int, text: str) -> dict[str, Any]:
    return {
        "message": {
            "from": {"id": uid, "first_name": f"U{uid}", "username": f"u{uid}"},
            "chat": {"id": uid, "type": "private"},
            "text": text,
        }
    }


def _cb(uid: int, data: str) -> dict[str, Any]:
    return {
        "callback_query": {
            "id": f"cb-{uid}",
            "from": {"id": uid},
            "data": data,
            "message": {"message_id": 5, "chat": {"id": uid, "type": "private"}},
        }
    }


@pytest.mark.asyncio
async def test_first_run_claim_invite_only_silent_drop_and_ban_flow(tmp_path: Path) -> None:
    async with _env(tmp_path, owner_id=None) as (ctrl, acp, calls):
        code = ctrl.auth.claim_code
        assert code is not None
        await ctrl.handle_update(_dm(100, f"/start claim_{code}"))
        assert ctrl.auth.is_owner(100)

        calls.clear()
        await ctrl.handle_update(_dm(200, f"/start claim_{code}"))
        assert not ctrl.auth.is_owner(200)
        assert calls == []

        inv_tok = ctrl.auth.create_invite_link().split("inv_", 1)[1]
        assert ctrl.auth.count_active_invites() == 1
        await ctrl.handle_update(_dm(200, f"/start inv_{inv_tok}"))
        assert ctrl.auth.get_role(200) == "guest"
        assert ctrl.auth.count_active_invites() == 0
        assert any(
            m == "setMyCommands" and p.get("scope") == {"type": "chat", "chat_id": 200}
            for m, p in calls
        )

        # Used invite, bare /start, random text, and fake claim must all silently drop.
        calls.clear()
        for text in (f"/start inv_{inv_tok}", "/start", "hello bot", "/start claim_bad"):
            await ctrl.handle_update(_dm(300, text))
        assert ctrl.auth.get_role(300) is None
        assert ctrl.user_store.get_user(300) is None
        assert calls == []

        # Revoking active invites invalidates unused links immediately.
        rev_tok = ctrl.auth.create_invite_link().split("inv_", 1)[1]
        assert ctrl.auth.count_active_invites() == 1
        await ctrl.handle_update(_cb(100, CB_ADMIN.encode("inv_revoke")))
        assert ctrl.auth.count_active_invites() == 0
        calls.clear()
        await ctrl.handle_update(_dm(300, f"/start inv_{rev_tok}"))
        assert ctrl.auth.get_role(300) is None
        assert calls == []

        # Banning closes active ACP session, clears per-user slash commands, and blocks new invites.
        await ctrl.open_chat_session(200, 0, announce=False, user_id=200)
        calls.clear()
        await ctrl.handle_update(_cb(100, CB_ADMIN.encode("ban", 200)))
        assert ctrl.auth.get_role(200) == "banned"
        assert acp.closed == ["sid-1"]
        assert any(
            m == "deleteMyCommands" and p.get("scope") == {"type": "chat", "chat_id": 200}
            for m, p in calls
        )
        inv2 = ctrl.auth.create_invite_link().split("inv_", 1)[1]
        calls.clear()
        await ctrl.handle_update(_dm(200, f"/start inv_{inv2}"))
        assert ctrl.auth.get_role(200) == "banned"
        assert calls == []

        # Owner can delete non-owner records (banned/legacy pending), but never the owner row.
        ctrl.user_store.upsert_user(user_id=400, role="pending", display_name="Legacy")
        await ctrl.handle_update(_cb(100, CB_ADMIN.encode("del", 400)))
        assert ctrl.user_store.get_user(400) is None
        await ctrl.handle_update(_cb(100, CB_ADMIN.encode("del", 100)))
        assert ctrl.user_store.get_user(100) is not None


@pytest.mark.asyncio
async def test_invite_and_restore_fail_closed_when_guest_disabled(tmp_path: Path) -> None:
    async with _env(tmp_path, owner_id=100, guest_enabled=False) as (ctrl, _acp, calls):
        inv_tok = ctrl.auth.create_invite_link().split("inv_", 1)[1]
        calls.clear()
        await ctrl.handle_update(_dm(200, f"/start inv_{inv_tok}"))
        assert ctrl.auth.get_role(200) is None
        assert ctrl.user_store.get_user(200) is None
        assert calls == []

        ctrl.user_store.upsert_user(user_id=300, role="banned", display_name="OldGuest")
        await ctrl.handle_update(_cb(100, CB_ADMIN.encode("appr", 300)))
        assert ctrl.auth.get_role(300) == "banned"
        assert any(m == "answerCallbackQuery" and p.get("show_alert") is True for m, p in calls)


@pytest.mark.asyncio
async def test_stealth_commands_clear_default_and_scope_per_guest(tmp_path: Path) -> None:
    async with _env(tmp_path, owner_id=100) as (ctrl, _acp, calls):
        calls.clear()
        await clear_default_commands(ctrl.tg)
        await sync_guest_commands(ctrl.tg, 200, locale="ru")
        await clear_user_commands(ctrl.tg, 200)
        assert ("deleteMyCommands", {}) in calls
        assert any(
            m == "setMyCommands"
            and p.get("scope") == {"type": "chat", "chat_id": 200}
            and len(p.get("commands", [])) == 7
            for m, p in calls
        )
        assert ("deleteMyCommands", {"scope": {"type": "chat", "chat_id": 200}}) in calls


@pytest.mark.asyncio
async def test_dm_only_guests_anti_idor_and_enforced_model(tmp_path: Path) -> None:
    async with _env(tmp_path, owner_id=100) as (ctrl, acp, calls):
        owner_rec = await ctrl.open_chat_session(100, 0, announce=False, user_id=100)
        batch_cb = ctrl.register_original_batch([tmp_path / "x.png"], user_id=100)
        ctrl.user_store.upsert_user(user_id=200, role="guest", display_name="Guest")

        calls.clear()
        await ctrl.handle_update(
            {
                "message": {
                    "from": {"id": 200},
                    "chat": {"id": -1001, "type": "supergroup"},
                    "text": "hi group",
                }
            }
        )
        assert calls == []

        _, guest_kb = ctrl.build_menu_screen(200, 0, user_id=200)
        btn_texts = [b["text"] for row in guest_kb["inline_keyboard"] for b in row]
        assert not any(
            t in btn_texts
            for t in ("🧠 Model", "📊 Quotas", "🔐 Access", "🧠 Модель", "📊 Квоты", "🔐 Доступ")
        )
        await ctrl.handle_update(_dm(200, "/model"))
        assert "restricted to the administrator" in calls[-1][1]["text"]
        for forged in (
            CB_MODEL.encode(0),
            CB_ADMIN.encode("list", 0),
            CB_RESUME.encode(owner_rec.session_id),
            batch_cb,
        ):
            await ctrl.handle_update(_cb(200, forged))
        assert ctrl.store.get(200, 0) is None

        await ctrl.handle_update(_dm(200, "привет"))
        await asyncio.sleep(0.05)
        guest_rec = ctrl.store.get(200, 0)
        assert guest_rec is not None and guest_rec.model == "gemini-4-carbon"
        assert guest_rec.effort == "low"
        await ctrl.handle_update(_cb(100, CB_ADMIN.encode("ms", 200, 1)))
        await ctrl.handle_update(_cb(100, CB_ADMIN.encode("es", 200, "medium")))
        updated = ctrl.store.get(200, 0)
        assert updated is not None and updated.model == "claude-sonnet-5-5"
        assert updated.effort == "medium"
        assert (guest_rec.session_id, "claude-sonnet-5-5", "low") in acp.model_changes

        # Admin toggles per-user sandbox shell via CB_ADMIN("sh", 200) live without restart.
        assert not ctrl.is_guest_shell_allowed(200)
        await ctrl.handle_update(_cb(100, CB_ADMIN.encode("sh", 200)))
        assert ctrl.is_guest_shell_allowed(200)
        assert ctrl.guest_session_mode(200) == "guest_shell"
        await ctrl.handle_update(_cb(100, CB_ADMIN.encode("sh", 200)))
        assert not ctrl.is_guest_shell_allowed(200)
        assert ctrl.guest_session_mode(200) == "guest"


def test_log_redaction_strips_claim_invite_and_oauth_codes() -> None:
    scrubbed = redact_sensitive_tokens(
        None,
        "info",
        {
            "msg": "start claim_SecretClaimToken123 inv_SecretInviteToken456",
            "url": "https://antigravity.google/oauth-callback?code=4/0AbCdEfGhIjKlMnOpQr&state=ok",
        },
    )
    assert "SecretClaimToken123" not in scrubbed["msg"]
    assert "SecretInviteToken456" not in scrubbed["msg"]
    assert "AbCdEfGhIjKlMnOpQr" not in scrubbed["url"]
