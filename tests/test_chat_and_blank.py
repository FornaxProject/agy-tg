"""Tests for 'General Chat' mode, unassigned prompt routing, and 'Project Blank' wizard."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import AcpSessionInfo, ModelChoice, PromptResult
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.project_blank import ProjectDraft, parse_name_and_description
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.ui_blank import (
    CB_BLANK,
    CB_UNASSIGNED,
    render_blank_refs_picker,
    render_blank_wizard,
    render_unassigned_prompt,
)
from agy_tg.ui_menus import GRID_BTN_LIMIT, LIST_BTN_LIMIT


def _assert_limits(kb: dict[str, Any]) -> None:
    for row in kb["inline_keyboard"]:
        limit = LIST_BTN_LIMIT if len(row) == 1 else GRID_BTN_LIMIT
        for btn in row:
            assert len(btn["text"]) <= limit, f"Too long ({len(btn['text'])}>{limit}): {btn}"
            assert len(btn["callback_data"].encode("utf-8")) <= 64


def _msg_upd(chat_id: int, text: str, *, tid: int = 0) -> dict[str, Any]:
    msg: dict[str, Any] = {"from": {"id": 777}, "chat": {"id": chat_id}, "text": text}
    if tid:
        msg["message_thread_id"] = tid
    return {"message": msg}


def _cb_upd(chat_id: int, data: str, *, mid: int = 1, tid: int = 0) -> dict[str, Any]:
    msg: dict[str, Any] = {"message_id": mid, "chat": {"id": chat_id}}
    if tid:
        msg["message_thread_id"] = tid
    return {"callback_query": {"id": "cb", "from": {"id": 777}, "data": data, "message": msg}}


def test_parse_name_and_description_and_wizard_screens() -> None:
    assert parse_name_and_description("my-tool") == ("my-tool", "")
    assert parse_name_and_description("my-tool — Монитор дисков") == ("my-tool", "Монитор дисков")
    assert parse_name_and_description("my-tool: Краткое ТЗ") == ("my-tool", "Краткое ТЗ")
    assert parse_name_and_description("Сделай бота для посылок") == (
        None,
        "Сделай бота для посылок",
    )

    draft = ProjectDraft(group="infra", template="python-bot", refs=["libs/tg-kit"])
    t_inc, kb_inc = render_blank_wizard(draft)
    assert "incubator" in t_inc.lower()
    _assert_limits(kb_inc)
    assert any(
        b.get("style") == "primary" and "incubator" in b["text"].lower()
        for row in kb_inc["inline_keyboard"]
        for b in row
    )

    draft.slug = "disk-watch"
    draft.description = "Диски и алерты"
    t_scaf, kb_scaf = render_blank_wizard(draft)
    assert "infra/disk-watch" in t_scaf
    _assert_limits(kb_scaf)
    assert any(
        b.get("style") == "success" and "/init" in b["text"]
        for row in kb_scaf["inline_keyboard"]
        for b in row
    )

    _, kb_refs = render_blank_refs_picker(
        ["libs/tg-kit", "infra/agy-tg", "apps/demo-api"], {"libs/tg-kit"}
    )
    _assert_limits(kb_refs)
    _, kb_un = render_unassigned_prompt("Привет, объясни WAL в SQLite")
    _assert_limits(kb_un)
    assert kb_un["inline_keyboard"][0][0]["style"] == "primary"


class _RecordingAcp(AcpClient):
    """In-memory ACP double recording sessions, modes, refs, and prompts."""

    def __init__(self) -> None:
        super().__init__("agy")
        self.available_models = [ModelChoice("gemini-4-neon", "Gemini 4 Neon")]
        self.sessions: list[dict[str, Any]] = []
        self.prompts: list[tuple[str, str]] = []
        self.closed: list[str] = []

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
        _ = locale
        sid = f"sid-{len(self.sessions) + 1}"
        self.sessions.append({"sid": sid, "cwd": cwd, "extra_dirs": extra_dirs, "mode": mode})
        return AcpSessionInfo(sid, model or "gemini-4-neon", effort or "high")

    async def close_session(self, session_id: str) -> None:
        self.closed.append(session_id)

    async def prompt(
        self, session_id: str, blocks: list[dict[str, Any]], *, timeout: float = 1800.0
    ) -> PromptResult:
        txt = " ".join(str(b.get("text", "")) for b in blocks)
        self.prompts.append((session_id, txt))
        cb = self._listeners.get(session_id)
        if cb is not None:
            await cb(
                session_id,
                {"sessionUpdate": "agent_message_chunk", "content": {"text": "Ок, принято."}},
            )
        return PromptResult(stop_reason="end_turn", total_tokens=100)


@pytest.mark.asyncio
async def test_unassigned_chat_and_blank_scaffold_and_incubator_flows(tmp_path: Path) -> None:
    (tmp_path / "libs" / "tg-kit").mkdir(parents=True)
    calls: list[tuple[str, dict[str, Any]]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((method, payload))
        res: Any = {"message_id": len(calls)} if method == "sendMessage" else True
        return httpx.Response(200, json={"ok": True, "result": res})

    http = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=777,
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch-chat",
    )
    acp = _RecordingAcp()
    store = SessionStore(cfg.db_path)
    policy = AccessPolicy(allowed_user_ids=frozenset({777}), admin_user_ids=frozenset({777}))

    async with TelegramClient(cfg.bot_token, http_client=http) as tg:
        ctrl = BridgeController(settings=cfg, client=tg, acp=acp, store=store, policy=policy)
        try:
            # 1. Empty DM -> mode picker -> 'chat' opens scratch session and flushes prompt.
            await ctrl.handle_update(_msg_upd(777, "Что такое WAL?"))
            assert "Where should this message go?" in calls[-1][1]["text"]
            await ctrl.handle_update(_cb_upd(777, CB_UNASSIGNED.encode("chat"), mid=1))
            await asyncio.sleep(0.05)
            assert acp.sessions[0]["mode"] == "chat"
            assert acp.sessions[0]["cwd"] == str(cfg.scratch_dir)
            assert acp.prompts[0] == ("sid-1", "Что такое WAL?")
            chat_rec = store.get(777, 0)
            assert chat_rec is not None and chat_rec.mode == "chat"

            # 2. Topic #10 -> Blank wizard -> refs + slug/TZ -> scaffold + /init.
            await ctrl.handle_update(_msg_upd(-1001, "Бот мониторинга дисков", tid=10))
            await ctrl.handle_update(_cb_upd(-1001, CB_UNASSIGNED.encode("blank"), mid=5, tid=10))
            assert ctrl.drafts[(-1001, 10)].description == "Бот мониторинга дисков"
            for data in (
                CB_BLANK.encode("grp", "infra"),
                CB_BLANK.encode("tpl", "empty"),
                CB_BLANK.encode("refs", "all", 0),
                CB_BLANK.encode("rtog", 0, "all", 0),
                CB_BLANK.encode("input"),
            ):
                await ctrl.handle_update(_cb_upd(-1001, data, mid=5, tid=10))
            await ctrl.handle_update(_msg_upd(-1001, "disk-guard — Контроль SMART", tid=10))
            await ctrl.handle_update(_cb_upd(-1001, CB_BLANK.encode("launch"), mid=5, tid=10))
            await asyncio.sleep(0.05)
            created = tmp_path / "infra" / "disk-guard"
            assert created.is_dir() and (created / ".git").is_dir()
            assert acp.sessions[1]["mode"] == "project"
            assert acp.sessions[1]["extra_dirs"] == (str(tmp_path / "libs" / "tg-kit"),)
            assert "/init" in acp.prompts[1][1]

            # 3. Topic #20 -> Blank incubator without slug (no directory created).
            await ctrl.handle_update(_msg_upd(-1001, "/blank Идея нового трекера", tid=20))
            await ctrl.handle_update(_cb_upd(-1001, CB_BLANK.encode("launch"), mid=9, tid=20))
            await asyncio.sleep(0.05)
            assert acp.sessions[2]["mode"] == "blank"
            assert (
                "incubator" in acp.prompts[2][1].lower() or "инкубатор" in acp.prompts[2][1].lower()
            )
        finally:
            store.close()
            await http.aclose()
