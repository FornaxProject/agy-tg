"""Hermetic tests for Stage 3 multi-host Telegram UX, /host, per-host quotas, and RBAC."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import AcpSessionInfo, ModelChoice, PromptResult
from agy_tg.artifacts import ArtifactInfo
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.host_registry import HostBackend, HostRegistry
from agy_tg.host_types import LOCAL_HOST_ID, HostConfig, HostHealth, RemoteFileStat
from agy_tg.local_transport import LocalTransport
from agy_tg.pinned_status import format_pinned_card
from agy_tg.project_blank import ProjectDraft
from agy_tg.quota import QuotaRow
from agy_tg.store import SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.ui_hosts import CB_HOST
from agy_tg.ui_menus import CB_MODEL
from agy_tg.worker_pool import WorkerPool


class _TgSpy(TelegramClient):
    def __init__(self) -> None:
        super().__init__(SecretStr("123456:TESTTOKEN"))
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call_method(
        self, method: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.calls.append((method, dict(payload or {})))
        return {"message_id": len(self.calls)}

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
            (
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "text": text,
                    "reply_markup": reply_markup,
                },
            )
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


class _SpyAcp(AcpClient):
    def __init__(self, tag: str) -> None:
        super().__init__("agy", check_binary_stale=False)
        self.tag = tag
        self.process_epoch = 1
        self._running = True
        self.available_models = [
            ModelChoice("gemini-4-neon", "Gemini 4 Neon"),
            ModelChoice("claude-4-sonnet", "Claude 4 Sonnet"),
        ]
        self.available_efforts = ["low", "medium", "high"]
        self.set_models: list[tuple[str, str, str | None]] = []
        self._seq = 0

    @property
    def is_running(self) -> bool:
        return self._running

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
            f"{self.tag}-{self._seq}",
            model or "gemini-4-neon",
            effort or "high",
            list(self.available_models),
            list(self.available_efforts),
        )

    async def resume_session(
        self, *, session_id: str, cwd: str, extra_dirs: tuple[str, ...] = ()
    ) -> AcpSessionInfo:
        return AcpSessionInfo(
            session_id,
            "gemini-4-neon",
            "high",
            list(self.available_models),
            list(self.available_efforts),
        )

    async def set_model(self, session_id: str, model_id: str, *, effort: str | None = None) -> None:
        self.set_models.append((session_id, model_id, effort))

    async def prompt(
        self, session_id: str, blocks: list[dict[str, Any]], *, timeout: float = 1800.0
    ) -> PromptResult:
        cb = self._listeners.get(session_id)
        if cb is not None:
            await cb(
                session_id,
                {"sessionUpdate": "agent_message_chunk", "content": {"text": f"reply:{self.tag}"}},
            )
        return PromptResult(stop_reason="end_turn", total_tokens=150)


class _StubRemoteTransport:
    def __init__(self, cfg: HostConfig, *, online: bool = True) -> None:
        self._cfg = cfg
        self.online = online
        self.projects = ["work/erp-api", "oss/agy-tg"]
        self.quota_rows = [
            QuotaRow("Gemini", "Five Hour", 42, "2026-12-12T00:00:00Z", "gemini-5h", 0.42)
        ]

    @property
    def host_id(self) -> str:
        return self._cfg.host_id

    @property
    def is_local(self) -> bool:
        return False

    @property
    def projects_root(self) -> str:
        return self._cfg.projects_root or "/home/wsl/projects"

    @property
    def brain_root(self) -> str:
        return self._cfg.brain_root or "/home/wsl/.gemini/brain"

    @property
    def scratch_dir(self) -> str:
        return self._cfg.scratch_dir or "/home/wsl/scratch"

    def acp_command(self) -> tuple[str, ...]:
        return ("ssh", "-T", self._cfg.ssh_target, "agy", "acp")

    async def list_projects(self) -> list[str]:
        if not self.online:
            raise RuntimeError("offline")
        return list(self.projects)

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
        return HostHealth(
            online=self.online,
            latency_ms=8.5 if self.online else None,
            error="" if self.online else "connection refused",
            agy_version="1.5.29" if self.online else "",
        )

    async def fetch_quota(self) -> list[QuotaRow]:
        if not self.online:
            raise RuntimeError("offline")
        return list(self.quota_rows)

    async def list_cli_models(self) -> list[ModelChoice]:
        return [ModelChoice("gemini-4-neon", "Gemini 4 Neon")]


def _setup_multi_host(
    tmp_path: Path, *, multi: bool = True, remote_online: bool = True
) -> tuple[BridgeController, _TgSpy, _SpyAcp, _SpyAcp, _StubRemoteTransport, SessionStore]:
    cfg = Settings(
        _env_file=None,
        bot_token=SecretStr("123456:TESTTOKEN"),
        owner_id=100,
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
        hosts_file=tmp_path / "hosts.toml",
        locale="ru",
        status_edit_interval_sec=99.0,
    )
    (cfg.projects_root / "infra" / "core").mkdir(parents=True)
    store = SessionStore(cfg.db_path)
    tg = _TgSpy()
    lacp, racp = _SpyAcp("loc"), _SpyAcp("wsl")
    lcfg = HostConfig(
        host_id=LOCAL_HOST_ID,
        kind="local",
        label="Primary Server",
        projects_root=str(cfg.projects_root),
        brain_root=str(cfg.brain_root),
        scratch_dir=str(cfg.scratch_dir),
        agy_bin=cfg.agy_bin,
    )
    rcfg = HostConfig(
        host_id="laptop-wsl",
        kind="ssh",
        label="Laptop WSL",
        ssh_target="laptop-wsl",
        projects_root="/home/wsl/projects",
        brain_root="/home/wsl/.gemini/brain",
        scratch_dir="/home/wsl/scratch",
        agy_bin="~/.local/bin/agy",
    )
    rtr = _StubRemoteTransport(rcfg, online=remote_online)
    backends = [HostBackend(lcfg, LocalTransport(lcfg), lacp, WorkerPool(lacp))]
    if multi:
        backends.append(
            HostBackend(
                rcfg,
                rtr,
                racp,
                WorkerPool(racp),
                project_cache=["work/cached-only"],
            )
        )
    reg = HostRegistry(backends)

    async def _local_quota() -> list[QuotaRow]:
        return [QuotaRow("Gemini", "Five Hour", 95, "2026-12-12T00:00:00Z", "gemini-5h", 0.95)]

    ctrl = BridgeController(
        settings=cfg,
        client=tg,
        acp=lacp,
        store=store,
        policy=AccessPolicy(
            allowed_user_ids=frozenset({100, 200}), admin_user_ids=frozenset({100})
        ),
        quota_fetcher=_local_quota,
        hosts=reg,
    )
    ctrl.user_store.upsert_user(user_id=200, role="guest", username="guest1")
    return ctrl, tg, lacp, racp, rtr, store


async def test_single_host_hides_host_buttons_and_badges(tmp_path: Path) -> None:
    ctrl, _tg, _lacp, _racp, _rtr, store = _setup_multi_host(tmp_path, multi=False)
    try:
        menu_txt, menu_kb = ctrl.build_menu_screen(100, 0, user_id=100)
        assert "Хост:" not in menu_txt
        all_cbs = [btn["callback_data"] for row in menu_kb["inline_keyboard"] for btn in row]
        assert not any(cb.startswith("h:") for cb in all_cbs)

        q_txt, q_kb = await ctrl.build_quota_screen(user_id=100, chat_id=100, thread_id=0)
        assert "95%" in q_txt
        assert "Хост:" not in q_txt
        q_cbs = [btn["callback_data"] for row in q_kb["inline_keyboard"] for btn in row]
        assert not any(cb.startswith("h:") for cb in q_cbs)
    finally:
        store.close()


async def test_multihost_command_rbac_separate_quotas_and_model_routing(tmp_path: Path) -> None:
    ctrl, tg, lacp, racp, _rtr, store = _setup_multi_host(tmp_path, multi=True)
    try:
        # Guest is denied /host and CB_HOST (fail-closed)
        await ctrl.handle_update(
            {
                "message": {
                    "chat": {"id": 200, "type": "private"},
                    "from": {"id": 200, "username": "guest1"},
                    "text": "/host laptop-wsl",
                }
            }
        )
        assert ctrl.chat_host_id(200, 0, user_id=200) == LOCAL_HOST_ID
        await ctrl.handle_update(
            {
                "callback_query": {
                    "id": "cb-g",
                    "from": {"id": 200, "username": "guest1"},
                    "data": CB_HOST.encode("set", "laptop-wsl", "menu"),
                    "message": {"message_id": 1, "chat": {"id": 200, "type": "private"}},
                }
            }
        )
        assert any(m == "answerCallbackQuery" and p.get("show_alert") is True for m, p in tg.calls)

        # Owner switches host via /host laptop-wsl
        await ctrl.handle_update(
            {
                "message": {
                    "chat": {"id": 100, "type": "private"},
                    "from": {"id": 100, "username": "owner"},
                    "text": "/host laptop-wsl",
                }
            }
        )
        assert ctrl.chat_host_id(100, 0, user_id=100) == "laptop-wsl"

        # Separate per-host quotas: local=95%, laptop-wsl=42%
        q_wsl_txt, q_wsl_kb = await ctrl.build_quota_screen(
            user_id=100, host_id="laptop-wsl", chat_id=100, thread_id=0
        )
        assert "Laptop WSL" in q_wsl_txt
        assert "42%" in q_wsl_txt
        assert "95%" not in q_wsl_txt
        q_cbs = [btn["callback_data"] for row in q_wsl_kb["inline_keyboard"] for btn in row]
        assert CB_HOST.encode("quota", LOCAL_HOST_ID) in q_cbs
        assert CB_HOST.encode("quota", "laptop-wsl") in q_cbs

        q_loc_txt, _ = await ctrl.build_quota_screen(
            user_id=100, host_id=LOCAL_HOST_ID, chat_id=100, thread_id=0
        )
        assert "Primary Server" in q_loc_txt
        assert "95%" in q_loc_txt

        # Open session on laptop-wsl, verify badges in menu, pinned card, sessions, and turn footer
        rec = await ctrl.open_new_session(
            100,
            0,
            "/home/wsl/projects/work/erp-api",
            (),
            announce=False,
            user_id=100,
            host_id="laptop-wsl",
        )
        assert rec.host_id == "laptop-wsl"
        menu_txt, _ = ctrl.build_menu_screen(100, 0, user_id=100)
        assert "Laptop WSL" in menu_txt
        assert "work/erp-api" in menu_txt
        pin_txt = format_pinned_card(ctrl, 100, 0, rec)
        assert "Laptop WSL" in pin_txt
        sess_txt, _ = ctrl.build_sessions_screen(100, 0, user_id=100)
        assert "[Laptop WSL]" in sess_txt

        # Changing model routes to remote ACP and preserves host_id
        await ctrl.handle_update(
            {
                "callback_query": {
                    "id": "cb-m",
                    "from": {"id": 100, "username": "owner"},
                    "data": CB_MODEL.encode("1"),
                    "message": {"message_id": 5, "chat": {"id": 100, "type": "private"}},
                }
            }
        )
        assert racp.set_models == [(rec.session_id, "claude-4-sonnet", "high")]
        assert lacp.set_models == []
        updated = ctrl.store.get(100, 0)
        assert updated is not None and updated.host_id == "laptop-wsl"

        # Turn footer contains host badge
        await ctrl.submit_prompt(100, 0, "hello", [], user_id=100)
        await asyncio.gather(*list(ctrl._active_turns.values()))
        assert any(
            m == "sendMessage"
            and "Laptop WSL" in str(p.get("text", ""))
            and "reply:wsl" in str(p.get("text", ""))
            for m, p in tg.calls
        )
    finally:
        store.close()


async def test_offline_remote_projects_screen_shows_cached_list_and_banner(tmp_path: Path) -> None:
    ctrl, _tg, _lacp, _racp, _rtr, store = _setup_multi_host(
        tmp_path, multi=True, remote_online=False
    )
    try:
        ctrl.set_chat_host_id(100, 0, "laptop-wsl")
        txt, kb = await ctrl.build_projects_screen_async(100, 0, user_id=100)
        assert "недоступен" in txt
        assert "Laptop WSL" in txt
        all_labels = [btn["text"] for row in kb["inline_keyboard"] for btn in row]
        assert any("work/cached-only" in lbl for lbl in all_labels)
    finally:
        store.close()
