"""Stage 1 quota-share tests: JSON usage parsing, 10% 5h/7d enforcement, and window reset."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import AcpSessionInfo, ModelChoice, PromptResult, parse_cli_models
from agy_tg.admin_ui import CB_ADMIN
from agy_tg.auth import AuthManager
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.quota import QuotaRow, parse_usage_json
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.user_store import UserStore


class _QuotaAcp(AcpClient):
    """Minimal ACP double counting executed prompts."""

    def __init__(self) -> None:
        super().__init__("agy")
        self.process_epoch = 1
        self.available_models = [ModelChoice("gemini-4-carbon", "Gemini 4 Carbon")]
        self.prompts: list[str] = []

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
        return AcpSessionInfo("sid-q1", model or "gemini-4-carbon", effort or "low")

    async def prompt(
        self, session_id: str, blocks: list[dict[str, Any]], *, timeout: float = 1800.0
    ) -> PromptResult:
        _ = (blocks, timeout)
        self.prompts.append(session_id)
        return PromptResult(stop_reason="end_turn", total_tokens=1500)


def _rows(f5: float, fw: float, r5: str = "2026-12-09T00:00:00Z") -> list[QuotaRow]:
    return [
        QuotaRow(
            "Gemini Models", "Five Hour Limit Remaining", round(f5 * 100), r5, "gemini-5h", f5
        ),
        QuotaRow(
            "Gemini Models",
            "Weekly Limit Remaining",
            round(fw * 100),
            "2026-12-13T12:00:00Z",
            "gemini-weekly",
            fw,
        ),
    ]


def test_parse_usage_json_preserves_float64_fraction() -> None:
    raw = json.dumps(
        {
            "command": {
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "remaining_fraction": 0.951159,
                                    "reset_time": "2026-12-09T00:00:00Z",
                                },
                                {
                                    "id": "gemini-weekly",
                                    "name": "Weekly Limit Remaining",
                                    "remaining_fraction": 0.95,
                                    "reset_time": "2026-12-13T12:00:00Z",
                                },
                            ],
                        }
                    ]
                }
            }
        }
    )
    parsed = parse_usage_json(raw)
    assert len(parsed) == 2
    assert parsed[0].bucket_id == "gemini-5h"
    assert abs(parsed[0].fraction - 0.951159) < 1e-6


@pytest.mark.asyncio
async def test_10pct_5h_and_weekly_limits_with_auto_reset_and_admin_override(
    tmp_path: Path,
) -> None:
    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=100,
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
        guest_enabled=True,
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

    # Turn 1 spends 6%, Turn 2 spends 5% (11% >= 10%) -> blocked on 5h.
    # 5h resets -> blocked on weekly (11% >= 10%) -> admin raises weekly to 20% -> allowed.
    q_seq = [
        _rows(1.00, 1.00),
        _rows(0.94, 0.94),
        _rows(0.94, 0.94),
        _rows(0.89, 0.89),
        _rows(0.89, 0.89),
        _rows(1.00, 0.89, r5="2026-12-09T05:00:00Z"),
        _rows(1.00, 0.89, r5="2026-12-09T05:00:00Z"),
        _rows(0.98, 0.87, r5="2026-12-09T05:00:00Z"),
    ]

    async def _fetch_q() -> list[QuotaRow]:
        return q_seq.pop(0) if len(q_seq) > 1 else q_seq[0]

    acp = _QuotaAcp()
    store = SessionStore(cfg.db_path)
    auth = AuthManager(settings=cfg, store=store, user_store=UserStore(store.conn))
    policy = AccessPolicy(allowed_user_ids=frozenset(), admin_user_ids=frozenset())

    def _dm(text: str) -> dict[str, Any]:
        return {
            "message": {
                "from": {"id": 200},
                "chat": {"id": 200, "type": "private"},
                "text": text,
            }
        }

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
                quota_fetcher=_fetch_q,
                guest_acp=acp,
                guest_quota_fetcher=_fetch_q,
            )
            ctrl.user_store.upsert_user(
                user_id=200, role="guest", limit_5h_pct=10.0, limit_weekly_pct=10.0
            )
            await ctrl.handle_update(_dm("turn 1"))
            await asyncio.sleep(0.05)
            await ctrl.handle_update(_dm("turn 2"))
            await asyncio.sleep(0.05)
            assert len(acp.prompts) == 2

            await ctrl.handle_update(_dm("turn 3 blocked 5h"))
            await asyncio.sleep(0.03)
            assert len(acp.prompts) == 2 and "5-hour quota" in calls[-1][1]["text"]

            await ctrl.handle_update(_dm("turn 4 blocked 7d"))
            await asyncio.sleep(0.03)
            assert len(acp.prompts) == 2 and "weekly quota" in calls[-1][1]["text"]

            await ctrl.handle_update(
                {
                    "callback_query": {
                        "id": "cb-lim",
                        "from": {"id": 100},
                        "data": CB_ADMIN.encode("ls", 200, "7d", 20),
                        "message": {"message_id": 5, "chat": {"id": 100, "type": "private"}},
                    }
                }
            )
            await ctrl.handle_update(_dm("turn 5 allowed"))
            await asyncio.sleep(0.05)
            assert len(acp.prompts) == 3
    finally:
        store.close()


@pytest.mark.asyncio
async def test_parse_cli_models_and_admin_model_picker_fallback(tmp_path: Path) -> None:
    parsed = parse_cli_models(
        "Fetching available models...\n"
        "gemini-4-neon-high\tGemini 4 Neon (High)\n"
        "gemini-4-neon-low\tGemini 4 Neon (Low)\n"
        "claude-sonnet-5-5-medium\tClaude Sonnet 5.5 (Medium)\n"
    )
    assert [(m.id, m.name) for m in parsed] == [
        ("gemini-4-neon", "Gemini 4 Neon"),
        ("claude-sonnet-5-5", "Claude Sonnet 5.5"),
    ]

    admin_acp, guest_acp = _QuotaAcp(), _QuotaAcp()
    admin_acp.available_models = []
    guest_acp.available_models = parsed
    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=100,
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
        guest_enabled=True,
    )
    store = SessionStore(cfg.db_path)
    auth = AuthManager(settings=cfg, store=store, user_store=UserStore(store.conn))
    policy = AccessPolicy(allowed_user_ids=frozenset(), admin_user_ids=frozenset())
    try:
        async with (
            httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(200, json={"ok": True, "result": True})
                )
            ) as http,
            TelegramClient(cfg.bot_token, http_client=http) as tg,
        ):
            ctrl = BridgeController(
                settings=cfg,
                client=tg,
                acp=admin_acp,
                store=store,
                policy=policy,
                auth=auth,
                guest_acp=guest_acp,
            )
            models = await ctrl.get_available_models()
            assert [m.id for m in models] == ["gemini-4-neon", "claude-sonnet-5-5"]
    finally:
        store.close()
