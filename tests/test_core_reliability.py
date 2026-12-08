"""Reliability tests for SessionStore history, AcpClient JSON-RPC/stderr, render, and turns."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import stat
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import PromptResult
from agy_tg.app import _configure_logging
from agy_tg.config import Settings
from agy_tg.render import chunk_markdown, md_to_tg_html
from agy_tg.store import SessionRecord, SessionStore
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.turn_runner import run_agent_turn


def test_store_preserves_history_and_migrates_legacy_db(tmp_path: Path) -> None:
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        """
        CREATE TABLE sessions (
            chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL, session_id TEXT NOT NULL,
            cwd TEXT NOT NULL, extra_dirs TEXT NOT NULL DEFAULT '[]',
            model TEXT NOT NULL, effort TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL, PRIMARY KEY (chat_id, thread_id)
        )
        """
    )
    conn.execute(
        "INSERT INTO sessions VALUES (1, 0, 'legacy-sid-0001', '/proj/a', '[]', 'g4', 'high', "
        "'a', '2026-12-01T00:00:00+00:00')"
    )
    conn.commit()
    conn.close()

    store = SessionStore(db)
    try:
        # Legacy row migrated into history automatically.
        assert store.get_by_session_id("legacy-sid-0001") is not None
        assert store.get_by_session_id("legacy-sid") is not None

        # Switching project in the same topic keeps previous session in history.
        store.upsert(
            chat_id=1,
            thread_id=0,
            session_id="sid-second-abcdef1234567890",
            cwd="/proj/b",
            extra_dirs=(),
            model="claude",
            effort="high",
            title="b",
        )
        recent_ids = [r.session_id for r in store.list_recent(10)]
        assert "legacy-sid-0001" in recent_ids
        assert "sid-second-abcdef1234567890" in recent_ids

        # Closing drops active binding and its history entry.
        store.delete(1, 0, drop_history=True)
        assert store.get(1, 0) is None
        assert store.get_by_session_id("sid-second") is None
        assert store.get_by_session_id("legacy-sid-0001") is not None
    finally:
        store.close()


def test_markdown_fence_chunking_italic_and_blockquotes() -> None:
    md = "> Note line 1\n> Note line 2\n\n* bullet\nUse *italic* and **bold**."
    html = md_to_tg_html(md)
    assert "<blockquote>Note line 1\nNote line 2</blockquote>" in html
    assert "<i>italic</i>" in html
    assert "<b>bold</b>" in html
    assert "* bullet" in html

    big_code = "```python\n" + "\n".join(f"x_{i} = {i}" for i in range(120)) + "\n```"
    chunks = chunk_markdown(big_code, max_len=350)
    assert len(chunks) >= 3
    for chunk in chunks:
        rendered = md_to_tg_html(chunk)
        assert rendered.startswith("<pre><code>")
        assert rendered.endswith("</code></pre>")


@pytest.mark.asyncio
async def test_acp_client_jsonrpc_stderr_drain_and_epoch(tmp_path: Path) -> None:
    fake_agy = tmp_path / "fake_agy.py"
    fake_agy.write_text(
        f"""#!{sys.executable}
import json, sys

for i in range(120):
    sys.stderr.write(f"debug stderr line {{i}} " + "x" * 200 + "\\n")
sys.stderr.flush()

for raw in sys.stdin:
    req = json.loads(raw)
    rid = req.get("id")
    method = req.get("method")
    if method == "initialize":
        resp = {{"jsonrpc": "2.0", "id": rid, "result": {{"protocolVersion": 1}}}}
    elif method == "session/new":
        resp = {{
            "jsonrpc": "2.0", "id": rid,
            "result": {{
                "sessionId": "sid-rpc-1",
                "configOptions": [
                    {{"id": "model", "currentValue": "g4",
                      "options": [{{"value": "g4", "name": "Gemini 4"}}]}},
                    {{"id": "thought_level", "currentValue": "high",
                      "options": [{{"value": "low"}}, {{"value": "high"}}]}},
                ],
            }},
        }}
    elif method == "session/prompt":
        upd = {{
            "jsonrpc": "2.0", "method": "session/update",
            "params": {{
                "sessionId": "sid-rpc-1",
                "update": {{"sessionUpdate": "agent_message_chunk", "content": {{"text": "Hi!"}}}},
            }},
        }}
        sys.stdout.write(json.dumps(upd) + "\\n")
        resp = {{
            "jsonrpc": "2.0", "id": rid,
            "result": {{"stopReason": "end_turn", "usage": {{"totalTokens": 1200}}}},
        }}
    else:
        resp = {{"jsonrpc": "2.0", "id": rid, "result": {{}}}}
    sys.stdout.write(json.dumps(resp) + "\\n")
    sys.stdout.flush()
""",
        encoding="utf-8",
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    client = AcpClient(str(fake_agy))
    received: list[dict[str, Any]] = []

    async def _cb(_sid: str, upd: dict[str, Any]) -> None:
        received.append(upd)

    try:
        info = await client.new_session(cwd=str(tmp_path))
        assert client.process_epoch == 1
        assert info.session_id == "sid-rpc-1"
        assert client.available_models[0].name == "Gemini 4"
        client.register_listener("sid-rpc-1", _cb)
        res = await client.prompt("sid-rpc-1", [{"type": "text", "text": "ping"}])
        assert res.total_tokens == 1200
        assert len(received) == 1
    finally:
        await client.stop()


class _SlowAcp(AcpClient):
    def __init__(self) -> None:
        super().__init__("agy")

    async def prompt(
        self, session_id: str, blocks: list[dict[str, Any]], *, timeout: float = 1800.0
    ) -> PromptResult:
        await asyncio.sleep(0.06)
        cb = self._listeners.get(session_id)
        if cb is not None:
            await cb(
                session_id,
                {"sessionUpdate": "agent_message_chunk", "content": {"text": "Done!"}},
            )
        return PromptResult(stop_reason="end_turn", total_tokens=0)


@pytest.mark.asyncio
async def test_turn_runner_ticker_survives_edit_errors_and_clean_footer(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((method, payload))
        if method == "editMessageText":
            return httpx.Response(400, json={"ok": False, "description": "Bad Request: transient"})
        res: Any = {"message_id": len(calls)} if method == "sendMessage" else True
        return httpx.Response(200, json={"ok": True, "result": res})

    http = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=1,
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
        status_edit_interval_sec=0.01,
    )
    rec = SessionRecord(1, 0, "sid-slow", str(tmp_path), (), "g4", "high", "t", "")
    async with TelegramClient(cfg.bot_token, http_client=http) as tg:
        try:
            await run_agent_turn(
                tg=tg,
                acp=_SlowAcp(),
                settings=cfg,
                chat_id=1,
                thread_id=0,
                rec=rec,
                project_label="infra/agy-tg",
                blocks=[{"type": "text", "text": "go"}],
                ticker_interval_sec=0.02,
            )
        finally:
            await http.aclose()

    assert any(m == "editMessageText" for m, _ in calls)
    final_msgs = [p["text"] for m, p in calls if m == "sendMessage"]
    assert "Done!" in final_msgs[-1]
    assert not final_msgs[-1].rstrip().endswith("· </i>")


def test_configure_logging_renders_exception_traceback(capsys: pytest.CaptureFixture[str]) -> None:
    _configure_logging()
    try:
        raise ValueError("secret_err_msg")
    except ValueError:
        structlog.get_logger("test_exc").exception("boom_event")
    record = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert record["event"] == "boom_event"
    assert "exc_info" not in record
    assert "Traceback" in record["exception"]
    assert "ValueError: secret_err_msg" in record["exception"]
