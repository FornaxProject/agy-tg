"""Hermetic unit tests for Stage 1 multi-host registry, DB migration, and parallel turns."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import AcpSessionInfo, ModelChoice, PromptResult
from agy_tg.artifacts import ArtifactInfo
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.host_registry import HostBackend, HostRegistry, load_host_configs
from agy_tg.host_types import LOCAL_HOST_ID, HostConfig, HostHealth, RemoteFileStat
from agy_tg.project_blank import ProjectDraft
from agy_tg.quota import QuotaRow
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.worker_pool import WorkerPool


class _FakeTelegram(TelegramClient):
    def __init__(self) -> None:
        super().__init__(SecretStr("123456:TESTTOKEN"))
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._mid = 1

    async def call_method(
        self, method: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.calls.append((method, dict(payload or {})))
        if method == "sendMessage":
            mid = self._mid
            self._mid += 1
            return {"message_id": mid}
        return {"ok": True}

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = True,
    ) -> None:
        self.calls.append(
            ("editMessageText", {"chat_id": chat_id, "message_id": message_id, "text": text})
        )

    async def answer_callback_query(
        self, callback_query_id: str, *, text: str | None = None, show_alert: bool = False
    ) -> Any:
        self.calls.append(
            (
                "answerCallbackQuery",
                {"callback_query_id": callback_query_id, "text": text, "show_alert": show_alert},
            )
        )
        return {"ok": True}

    async def upload_file(
        self,
        method: str,
        data: dict[str, str],
        files: dict[str, tuple[str, bytes, str]],
        *,
        timeout: float = 60.0,
    ) -> Any:
        self.calls.append((method, dict(data)))
        return {"message_id": 999}


class _FakeAcp(AcpClient):
    def __init__(self, prefix: str = "s") -> None:
        super().__init__("agy", check_binary_stale=False)
        self.prefix = prefix
        self.process_epoch = 1
        self._running = True
        self.available_models = [ModelChoice("gemini-4-neon", "Gemini 4 Neon")]
        self.available_efforts = ["low", "medium", "high"]
        self._seq = 0
        self.prompt_gate: asyncio.Event | None = None
        self.prompt_started: asyncio.Event = asyncio.Event()
        self.cancelled: list[str] = []
        self.closed: list[str] = []
        self.stopped = False

    @property
    def is_running(self) -> bool:
        return self._running

    async def start(self) -> None:
        self._running = True

    async def stop(self) -> None:
        self.stopped = True
        self._running = False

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
        self._seq += 1
        return AcpSessionInfo(
            session_id=f"{self.prefix}-{self._seq}",
            current_model=model or "gemini-4-neon",
            current_effort=effort or "high",
            models=self.available_models,
            efforts=self.available_efforts,
        )

    async def resume_session(
        self, *, session_id: str, cwd: str, extra_dirs: tuple[str, ...] = ()
    ) -> AcpSessionInfo:
        return AcpSessionInfo(
            session_id=session_id,
            current_model="gemini-4-neon",
            current_effort="high",
            models=self.available_models,
            efforts=self.available_efforts,
        )

    async def close_session(self, session_id: str) -> None:
        self.closed.append(session_id)

    async def cancel(self, session_id: str) -> None:
        self.cancelled.append(session_id)

    async def prompt(
        self, session_id: str, blocks: list[dict[str, Any]], *, timeout: float = 1800.0
    ) -> PromptResult:
        self.prompt_started.set()
        if self.prompt_gate is not None:
            await self.prompt_gate.wait()
        cb = self._listeners.get(session_id)
        if cb is not None:
            await cb(
                session_id,
                {"sessionUpdate": "agent_message_chunk", "content": {"text": f"ok:{self.prefix}"}},
            )
        return PromptResult(stop_reason="end_turn", total_tokens=100)


class _FakeRemoteTransport:
    def __init__(self, cfg: HostConfig, *, projects: list[str] | None = None) -> None:
        self._cfg = cfg
        self._projects = projects if projects is not None else ["work/dotnet-api"]
        self.quota_rows: list[QuotaRow] = [
            QuotaRow("Gemini", "Five Hour", 88, "2026-12-12T00:00:00Z", "gemini-5h", 0.88)
        ]

    @property
    def host_id(self) -> str:
        return self._cfg.host_id

    @property
    def is_local(self) -> bool:
        return False

    @property
    def projects_root(self) -> str:
        return self._cfg.projects_root or "/remote/projects"

    @property
    def brain_root(self) -> str:
        return self._cfg.brain_root or "/remote/brain"

    @property
    def scratch_dir(self) -> str:
        return self._cfg.scratch_dir or "/remote/scratch"

    def acp_command(self) -> tuple[str, ...]:
        return ("ssh", "-T", self._cfg.ssh_target, "agy", "acp")

    async def list_projects(self) -> list[str]:
        return list(self._projects)

    async def resolve_dir(self, raw: str, *, create_if_new: bool = False) -> str:
        return raw if raw.startswith("/") else f"{self.projects_root}/{raw}"

    async def ensure_scratch_dir(self) -> str:
        return self.scratch_dir

    async def dir_exists_nonempty(self, group: str, slug: str) -> bool:
        return False

    async def scaffold_project(self, draft: ProjectDraft) -> str:
        return f"{self.projects_root}/{draft.group}/{draft.slug}"

    async def upload_file(self, session_id: str, filename: str, data: bytes) -> str:
        return f"{self.brain_root}/{session_id}/.user_uploaded/{filename}"

    async def list_artifacts(self, session_id: str) -> list[ArtifactInfo]:
        return []

    async def filter_safe_files(
        self, candidates: list[str], allowed_roots: tuple[str, ...]
    ) -> list[RemoteFileStat]:
        return []

    async def read_file(
        self, path: str, *, allowed_roots: tuple[str, ...], max_bytes: int
    ) -> bytes:
        return b""

    async def check_health(self) -> HostHealth:
        return HostHealth(online=True, latency_ms=12.0, agy_version="1.5.29")

    async def fetch_quota(self) -> list[QuotaRow]:
        return list(self.quota_rows)

    async def list_cli_models(self) -> list[ModelChoice]:
        return [ModelChoice("gemini-4-neon", "Gemini 4 Neon")]


def _make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(
        _env_file=None,
        bot_token=SecretStr("123456:TESTTOKEN"),
        owner_id=100,
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
        hosts_file=tmp_path / "hosts.toml",
        status_edit_interval_sec=99.0,
        **overrides,
    )


def test_sqlite_legacy_v110_migration_adds_host_id_and_chat_hosts(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE sessions (
            chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL, session_id TEXT NOT NULL,
            cwd TEXT NOT NULL, extra_dirs TEXT NOT NULL DEFAULT '[]', model TEXT NOT NULL,
            effort TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'project', user_id INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (chat_id, thread_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE session_history (
            session_id TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
            cwd TEXT NOT NULL, extra_dirs TEXT NOT NULL DEFAULT '[]', model TEXT NOT NULL,
            effort TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'project', user_id INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        "INSERT INTO sessions VALUES "
        "(100, 0, 'old-s1', '/p/a', '[]', 'm', 'high', 'a', '2026-01-01', 'project', 100)"
    )
    conn.commit()
    conn.close()

    store = SessionStore(db_path)
    try:
        rec = store.get(100, 0)
        assert rec is not None
        assert rec.host_id == LOCAL_HOST_ID
        hist = store.get_by_session_id("old-s1")
        assert hist is not None and hist.host_id == LOCAL_HOST_ID
        assert store.get_chat_host(100, 0) is None
        store.set_chat_host(100, 0, "laptop-wsl")
        assert store.get_chat_host(100, 0) == "laptop-wsl"
    finally:
        store.close()


def test_load_host_configs_toml_json_and_validation(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    only_local = load_host_configs(cfg)
    assert [h.host_id for h in only_local] == [LOCAL_HOST_ID]

    cfg.hosts_file.write_text(
        '[hosts.local]\nlabel = "Primary Server"\n\n'
        '[hosts.laptop-wsl]\nkind = "ssh"\nlabel = "Laptop WSL"\n'
        'ssh_target = "laptop-wsl"\nmax_live_workers = 3\n',
        encoding="utf-8",
    )
    loaded = load_host_configs(cfg)
    assert [h.host_id for h in loaded] == [LOCAL_HOST_ID, "laptop-wsl"]
    assert loaded[0].display_label == "Primary Server"
    assert loaded[1].max_live_workers == 3

    bad_json = json.dumps({"bad-host": {"kind": "ssh", "ssh_target": "-oProxyCommand=id"}})
    with pytest.raises(ValueError, match="Invalid ssh_target"):
        load_host_configs(_make_settings(tmp_path, hosts_json=bad_json))


async def test_parallel_background_turns_same_dm_and_quota_isolation(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    store = SessionStore(cfg.db_path)
    tg = _FakeTelegram()
    local_acp = _FakeAcp("loc")
    remote_acp = _FakeAcp("wsl")
    local_acp.prompt_gate = asyncio.Event()
    remote_acp.prompt_gate = asyncio.Event()

    local_cfg = HostConfig(
        host_id=LOCAL_HOST_ID,
        kind="local",
        projects_root=str(cfg.projects_root),
        brain_root=str(cfg.brain_root),
        scratch_dir=str(cfg.scratch_dir),
        agy_bin=cfg.agy_bin,
    )
    remote_cfg = HostConfig(
        host_id="laptop-wsl",
        kind="ssh",
        label="Laptop WSL",
        ssh_target="laptop-wsl",
        projects_root="/remote/projects",
        brain_root="/remote/brain",
        scratch_dir="/remote/scratch",
        agy_bin="~/.local/bin/agy",
    )
    from agy_tg.local_transport import LocalTransport

    local_backend = HostBackend(
        config=local_cfg,
        transport=LocalTransport(local_cfg),
        acp=local_acp,
        pool=WorkerPool(local_acp, max_live_workers=2),
    )
    remote_backend = HostBackend(
        config=remote_cfg,
        transport=_FakeRemoteTransport(remote_cfg),
        acp=remote_acp,
        pool=WorkerPool(remote_acp, max_live_workers=2),
    )
    registry = HostRegistry([local_backend, remote_backend])
    ctrl = BridgeController(
        settings=cfg,
        client=tg,
        acp=local_acp,
        store=store,
        policy=AccessPolicy(allowed_user_ids=frozenset({100}), admin_user_ids=frozenset({100})),
        hosts=registry,
    )
    try:
        # Guest is always pinned to local even if chat default is remote
        ctrl.set_chat_host_id(100, 0, "laptop-wsl")
        assert ctrl.chat_host_id(100, 0, user_id=100) == "laptop-wsl"
        assert ctrl.chat_host_id(100, 0, user_id=999) == LOCAL_HOST_ID

        # Start turn A on local in DM (chat 100, thread 0)
        rec_local = await ctrl.open_chat_session(
            100, 0, announce=False, user_id=100, host_id=LOCAL_HOST_ID
        )
        await ctrl.submit_prompt(100, 0, "run local", [], user_id=100)
        await asyncio.wait_for(local_acp.prompt_started.wait(), timeout=2.0)
        assert rec_local.session_id in ctrl.active_session_ids(host_id=LOCAL_HOST_ID)

        # Switch same DM to laptop-wsl while local turn is still running
        rec_remote = await ctrl.open_chat_session(
            100, 0, announce=False, user_id=100, host_id="laptop-wsl"
        )
        assert not ctrl.is_turn_active(100, 0)  # current session on laptop-wsl is idle
        overlap_win = ctrl.quota_guard.begin_guest_window()
        await ctrl.submit_prompt(100, 0, "run wsl", [], user_id=100)
        await asyncio.wait_for(remote_acp.prompt_started.wait(), timeout=2.0)

        # Both turns run concurrently on independent hosts
        assert rec_local.session_id in ctrl.active_session_ids(host_id=LOCAL_HOST_ID)
        assert rec_remote.session_id in ctrl.active_session_ids(host_id="laptop-wsl")
        assert ctrl.active_turn_count(LOCAL_HOST_ID) == 1
        assert ctrl.active_turn_count("laptop-wsl") == 1

        # Release both gates and wait cleanly
        local_acp.prompt_gate.set()
        remote_acp.prompt_gate.set()
        await asyncio.gather(*list(ctrl._active_turns.values()))

        # Separate quota accounts: remote turn alone did not pollute local overlap guard
        # (local turn was already active before overlap_win, verify remote-only window next)
        win2 = ctrl.quota_guard.begin_guest_window()
        remote_acp.prompt_gate = None
        await ctrl.submit_prompt(100, 0, "second wsl", [], user_id=100)
        await asyncio.gather(*list(ctrl._active_turns.values()))
        assert not ctrl.quota_guard.had_owner_overlap(win2)
        assert overlap_win is not None
    finally:
        store.close()
