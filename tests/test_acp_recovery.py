"""Regression tests for ACP stale-binary auto-recovery and visible owner session errors."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient, is_stale_binary_error
from agy_tg.acp_types import AcpError, AcpSessionInfo, ModelChoice
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.worker_pool import WorkerPool


class _RecoverableAcp(AcpClient):
    """Test double simulating a stale `agy acp` process whose exe was replaced on disk."""

    def __init__(self, bin_path: Path, *, fail_once_with_stale: bool = False) -> None:
        super().__init__(str(bin_path))
        self.process_epoch = 1
        self.fail_once_with_stale = fail_once_with_stale
        self.restarts: list[str] = []
        self.available_models = [ModelChoice(id="gemini-4-neon", name="Gemini 4 Neon")]
        self._fake_alive = True
        st = os.stat(bin_path)
        self._binary_identity = (st.st_dev, st.st_ino)

    @property
    def is_running(self) -> bool:
        return self._fake_alive

    async def start(self) -> None:
        if self._fake_alive:
            return
        self._fake_alive = True
        st = os.stat(self._agy_bin)
        self._binary_identity = (st.st_dev, st.st_ino)
        self.process_epoch += 1

    async def stop(self) -> None:
        self._fake_alive = False
        self._binary_identity = None

    async def _request(
        self, method: str, params: dict[str, Any], *, timeout: float
    ) -> dict[str, Any]:
        _ = timeout
        if self.fail_once_with_stale and method in ("session/new", "session/resume"):
            self.fail_once_with_stale = False
            raise AcpError(
                f"ACP {method} error: {{'code': -32603, 'message': "
                "'Failed to start a Antigravity process for the session: "
                "starting worker: fork/exec /home/user/.local/bin/agy.123.old: "
                "no such file or directory'}}"
            )
        if method == "session/new":
            return {
                "sessionId": f"sid-epoch-{self.process_epoch}",
                "models": {"currentModelId": "gemini-4-neon", "availableModels": []},
            }
        if method == "session/resume":
            return {
                "sessionId": str(params.get("sessionId", "")),
                "models": {"currentModelId": "gemini-4-neon", "availableModels": []},
            }
        return {}

    async def restart(self, *, reason: str) -> None:
        self.restarts.append(reason)
        await super().restart(reason=reason)


def test_is_stale_binary_error_detects_deleted_old_exec() -> None:
    err = AcpError(
        "ACP session/new error: {'code': -32603, 'message': "
        "'Failed to start a Antigravity process for the session: "
        "starting worker: fork/exec /home/admin/.local/bin/agy.1796774959.old: "
        "no such file or directory'}"
    )
    assert is_stale_binary_error(err) is True
    assert (
        is_stale_binary_error(AcpError("ACP session/new error: live worker limit reached")) is False
    )
    assert is_stale_binary_error(RuntimeError("fork/exec no such file or directory")) is False


@pytest.mark.asyncio
async def test_acp_new_and_resume_auto_restart_on_stale_binary_error(tmp_path: Path) -> None:
    fake_bin = tmp_path / "agy"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    acp = _RecoverableAcp(fake_bin, fail_once_with_stale=True)

    info = await acp.new_session(cwd=str(tmp_path))
    assert acp.restarts == ["stale_binary"]
    assert acp.process_epoch == 2
    assert info.session_id == "sid-epoch-2"

    acp.fail_once_with_stale = True
    resumed = await acp.resume_session(session_id="sid-prev", cwd=str(tmp_path))
    assert acp.restarts == ["stale_binary", "stale_binary"]
    assert acp.process_epoch == 3
    assert resumed.session_id == "sid-prev"


@pytest.mark.asyncio
async def test_worker_pool_proactively_restarts_when_binary_replaced_and_idle(
    tmp_path: Path,
) -> None:
    fake_bin = tmp_path / "agy"
    fake_bin.write_text("v1", encoding="utf-8")
    acp = _RecoverableAcp(fake_bin, fail_once_with_stale=False)
    pool = WorkerPool(acp, max_live_workers=2)

    assert acp.is_binary_stale() is False
    # Atomic replace (as performed by self-updating binaries) changes inode
    replacement = tmp_path / "agy.new"
    replacement.write_text("v2", encoding="utf-8")
    os.replace(replacement, fake_bin)
    assert acp.is_binary_stale() is True

    info = await pool.acquire_new(
        cwd=str(tmp_path),
        extra_dirs=(),
        model=None,
        effort=None,
        mode="chat",
        active_ids=set(),
    )
    assert acp.restarts == ["binary_updated"]
    assert acp.process_epoch == 2
    assert info.session_id == "sid-epoch-2"
    assert acp.is_binary_stale() is False


class _AlwaysFailingAcp(AcpClient):
    """Fake ACP client that always fails session creation."""

    def __init__(self) -> None:
        super().__init__("agy")
        self.process_epoch = 1
        self.available_models = [ModelChoice(id="gemini-4-neon", name="Gemini 4 Neon")]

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
        _ = (cwd, extra_dirs, model, effort, mode, locale)
        raise AcpError("ACP session/new error: <fatal> backend down")

    async def resume_session(
        self, *, session_id: str, cwd: str, extra_dirs: tuple[str, ...] = ()
    ) -> AcpSessionInfo:
        _ = (session_id, cwd, extra_dirs)
        raise AcpError("ACP session/resume error: <fatal> backend down")


@pytest.mark.asyncio
async def test_owner_prompt_sends_visible_error_on_session_failure(tmp_path: Path) -> None:
    cfg = Settings(
        bot_token=SecretStr("123:test"),
        owner_id=42,
        locale="en",
        projects_root=tmp_path,
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
    )
    sent: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content.decode("utf-8")) if request.content else {}
        if method == "sendMessage":
            sent.append(payload)
            return httpx.Response(200, json={"ok": True, "result": {"message_id": len(sent)}})
        return httpx.Response(200, json={"ok": True, "result": True})

    store = SessionStore(cfg.db_path)
    store.upsert(
        chat_id=42,
        thread_id=0,
        session_id="old-sid",
        cwd=str(tmp_path),
        extra_dirs=(),
        model="gemini-4-neon",
        effort="high",
        title="test",
        mode="chat",
        user_id=42,
    )
    policy = AccessPolicy(allowed_user_ids=frozenset({42}), admin_user_ids=frozenset({42}))
    try:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http,
            TelegramClient(cfg.bot_token, http_client=http) as tg,
        ):
            ctrl = BridgeController(
                settings=cfg, client=tg, acp=_AlwaysFailingAcp(), store=store, policy=policy
            )
            await ctrl.handle_update(
                {
                    "message": {
                        "message_id": 5,
                        "from": {"id": 42},
                        "chat": {"id": 42, "type": "private"},
                        "text": "hello agent",
                    }
                }
            )
    finally:
        store.close()

    assert len(sent) == 1
    assert "&lt;fatal&gt; backend down" in sent[0]["text"]
