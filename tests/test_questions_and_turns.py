"""Tests for clean turn progress (no tech calls) and interactive ask_question UI."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import AcpSessionInfo, PromptResult
from agy_tg.artifacts import CB_ART
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.questions import CB_QUESTION, QuestionSession
from agy_tg.store import SessionRecord, SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.turn_runner import run_agent_turn


class _ScriptedAcp(AcpClient):
    """ACP test double emitting scripted session updates."""

    def __init__(self, updates: list[dict[str, Any]]) -> None:
        super().__init__("agy")
        self._updates = updates
        self.received_prompts: list[str] = []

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
        return AcpSessionInfo("sid-q", model or "gemini-4-neon", effort or "high")

    async def resume_session(
        self, *, session_id: str, cwd: str, extra_dirs: tuple[str, ...] = ()
    ) -> AcpSessionInfo:
        return AcpSessionInfo(session_id, "gemini-4-neon", "high")

    async def prompt(
        self, session_id: str, blocks: list[dict[str, Any]], *, timeout: float = 1800.0
    ) -> PromptResult:
        for b in blocks:
            if b.get("type") == "text":
                self.received_prompts.append(str(b["text"]))
        cb = self._listeners.get(session_id)
        if cb is not None:
            batch = list(self._updates)
            self._updates.clear()
            for upd in batch or [
                {"sessionUpdate": "agent_message_chunk", "content": {"text": "Принял ответы!"}}
            ]:
                await cb(session_id, upd)
        return PromptResult(stop_reason="end_turn", total_tokens=1500)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        bot_token=SecretStr("123:test"),
        owner_id=42,
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
        status_edit_interval_sec=0.0,
    )


def _record(tmp_path: Path) -> SessionRecord:
    return SessionRecord(
        chat_id=42,
        thread_id=0,
        session_id="sid-q",
        cwd=str(tmp_path / "scratch"),
        extra_dirs=(),
        model="gemini-4-neon",
        effort="high",
        title="💬 Просто чат",
        updated_at="2026-12-06T12:00:00+00:00",
        mode="chat",
    )


def _recorder(sent: list[tuple[str, dict[str, Any]]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        is_json = request.headers.get("content-type", "").startswith("application/json")
        body = json.loads(request.content.decode()) if is_json and request.content else {}
        sent.append((method, body))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(sent)}})

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_turn_hides_tech_tool_calls_and_does_not_concat_progress(tmp_path: Path) -> None:
    cfg = _settings(tmp_path)
    sent: list[tuple[str, dict[str, Any]]] = []
    acp = _ScriptedAcp(
        [
            {"sessionUpdate": "agent_message_chunk", "content": {"text": "Принял, работаю..."}},
            {"sessionUpdate": "tool_call", "name": "run_command", "title": "Run command"},
            {
                "sessionUpdate": "tool_call",
                "name": "update_focus",
                "args": {"focus": "Выравниваю перспективу"},
            },
            {"sessionUpdate": "tool_call", "name": "read_file", "title": "Read file"},
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"text": "Готово! Итоговый ответ."},
            },
        ]
    )
    async with (
        httpx.AsyncClient(transport=_recorder(sent)) as http,
        TelegramClient(cfg.bot_token, http_client=http) as tg,
    ):
        await run_agent_turn(
            tg=tg,
            acp=acp,
            settings=cfg,
            chat_id=42,
            thread_id=0,
            rec=_record(tmp_path),
            project_label="💬 Просто чат",
            blocks=[{"type": "text", "text": "сделай"}],
            ticker_interval_sec=0.0,
        )

    edits = [p["text"] for m, p in sent if m == "editMessageText"]
    assert any("Выравниваю перспективу" in t for t in edits)
    assert all("Run command" not in t and "Read file" not in t for t in edits)

    final_msgs = [p["text"] for m, p in sent if m == "sendMessage"]
    final_reply = final_msgs[-1]
    assert "Готово! Итоговый ответ." in final_reply
    assert "Принял, работаю" not in final_reply


@pytest.mark.asyncio
async def test_ask_question_interactive_flow_and_originals_button(tmp_path: Path) -> None:
    cfg = _settings(tmp_path)
    cfg.scratch_dir.mkdir(parents=True)
    img = cfg.scratch_dir / "photo.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n123")

    sent: list[tuple[str, dict[str, Any]]] = []
    q_args = {
        "questions": [
            {
                "question": "Как слать MD?",
                "options": ["(Recommended) Файлом", "Текстом"],
                "is_multi_select": False,
            },
            {
                "question": "Какие типы?",
                "options": ["PNG", "PDF"],
                "is_multi_select": True,
            },
        ]
    }
    acp = _ScriptedAcp(
        [
            {"sessionUpdate": "tool_call", "name": "ask_question", "args": q_args},
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"text": "\nКак слать MD?\n- [1] (Recommended) Файлом\n- [2] Текстом\n"},
            },
        ]
    )

    store = SessionStore(cfg.db_path)
    store.upsert(
        chat_id=42,
        thread_id=0,
        session_id="sid-q",
        cwd=str(cfg.scratch_dir),
        extra_dirs=(),
        model="gemini-4-neon",
        effort="high",
        title="chat",
        mode="chat",
    )

    captured: list[QuestionSession] = []
    policy = AccessPolicy(allowed_user_ids=frozenset({42}), admin_user_ids=frozenset({42}))
    async with (
        httpx.AsyncClient(transport=_recorder(sent)) as http,
        TelegramClient(cfg.bot_token, http_client=http) as tg,
    ):
        ctrl = BridgeController(settings=cfg, client=tg, acp=acp, store=store, policy=policy)
        ctrl.touch_loaded_session("sid-q")

        await run_agent_turn(
            tg=tg,
            acp=acp,
            settings=cfg,
            chat_id=42,
            thread_id=0,
            rec=_record(tmp_path),
            project_label="💬 Просто чат",
            blocks=[{"type": "text", "text": "вопросы"}],
            ticker_interval_sec=0.0,
            on_questions=captured.append,
        )
        assert len(captured) == 1
        ctrl.active_questions[(42, 0)] = captured[0]

        # Raw fallback "- [1]" must be suppressed; interactive card rendered
        send_texts = [p.get("text", "") for m, p in sent if m == "sendMessage"]
        assert not any("- [1]" in t for t in send_texts)
        assert any("Question 1 of 2" in t and "⭐" in t for t in send_texts)

        def _cb(data: str) -> dict[str, Any]:
            return {
                "callback_query": {
                    "id": "cb1",
                    "from": {"id": 42},
                    "data": data,
                    "message": {"message_id": 10, "chat": {"id": 42}},
                }
            }

        # Pick option 0 on Q1 -> advances to Q2
        await ctrl.handle_update(_cb(CB_QUESTION.encode("pick", 0, 0)))
        assert ctrl.active_questions[(42, 0)].index == 1

        # Toggle both options on Q2 and submit
        await ctrl.handle_update(_cb(CB_QUESTION.encode("tog", 1, 0)))
        await ctrl.handle_update(_cb(CB_QUESTION.encode("tog", 1, 1)))
        await ctrl.handle_update(_cb(CB_QUESTION.encode("next", 1)))
        await asyncio.sleep(0.05)

        assert (42, 0) not in ctrl.active_questions
        assert any("Файлом" in p and "PNG; PDF" in p for p in acp.received_prompts)

        # Originals button sends PNG as document
        orig_cb = ctrl.register_original_batch([img])
        assert CB_ART.decode(orig_cb) == ("orig", "1")
        await ctrl.handle_update(_cb(orig_cb))
        assert any(m == "sendDocument" for m, _ in sent)
