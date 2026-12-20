"""Telegram update controller connecting chats/topics to Antigravity ACP sessions."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from agy_tg import controller_runtime as rt
from agy_tg import message_pipeline as pipe
from agy_tg.acp_client import AcpClient
from agy_tg.attachments import guest_brain_root
from agy_tg.auth import ActorInfo, AuthManager
from agy_tg.commands import discover_project_groups, discover_projects
from agy_tg.config import Settings
from agy_tg.controller_facades import ControllerScreenMixin, Screen
from agy_tg.controller_runtime import _BoundedDict
from agy_tg.controller_sessions import ControllerSessionMixin
from agy_tg.host_registry import HostBackend, HostRegistry, ReloadReport, TransportFactory
from agy_tg.host_types import LOCAL_HOST_ID
from agy_tg.i18n import normalize_locale
from agy_tg.media_group import MediaGroupBuffer
from agy_tg.oauth_flow import OAuthLoginManager
from agy_tg.project_blank import ProjectDraft
from agy_tg.questions import QuestionSession
from agy_tg.quota import QuotaRow
from agy_tg.quota_guard import QuotaOverlapGuard
from agy_tg.slot_scheduler import SlotScheduler
from agy_tg.store import SessionRecord, SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.updater_apply import ApplyResult
from agy_tg.updater_callbacks import default_apply_update, default_restart_service
from agy_tg.updater_check import ReleaseChecker
from agy_tg.user_store import UserStore
from agy_tg.voice import VoiceTranscriber
from agy_tg.worker_pool import WorkerPool

__all__ = ["BridgeController", "Screen", "_BoundedDict"]


class BridgeController(ControllerScreenMixin, ControllerSessionMixin):
    """Routes Telegram updates to per-topic ACP sessions with non-blocking turns."""

    def __init__(
        self,
        *,
        settings: Settings,
        client: TelegramClient,
        acp: AcpClient,
        store: SessionStore,
        policy: AccessPolicy,
        auth: AuthManager | None = None,
        quota_fetcher: Callable[[], Awaitable[list[QuotaRow]]] | None = None,
        guest_acp: AcpClient | None = None,
        guest_quota_fetcher: Callable[[], Awaitable[list[QuotaRow]]] | None = None,
        oauth: OAuthLoginManager | None = None,
        voice: VoiceTranscriber | None = None,
        hosts: HostRegistry | None = None,
        ssh_transport_factory: TransportFactory | None = None,
        media_group_debounce_sec: float = 0.7,
        release_checker: ReleaseChecker | None = None,
        apply_update_fn: Callable[[str], Awaitable[ApplyResult]] | None = None,
        restart_service_fn: Callable[[str], Awaitable[tuple[bool, str]]] | None = None,
    ) -> None:
        self.cfg, self.tg, self.acp, self.guest_acp = settings, client, acp, guest_acp
        self.store, self._policy = store, policy
        self.user_store = auth.user_store if auth is not None else UserStore(store.conn)
        self.auth = (
            auth
            if auth is not None
            else AuthManager(settings=settings, store=store, user_store=self.user_store)
        )
        self.oauth = oauth if oauth is not None else OAuthLoginManager(settings)
        self.voice = (
            voice
            if voice is not None
            else VoiceTranscriber(
                model_name=settings.voice_model,
                language=settings.voice_language,
                idle_unload_sec=settings.voice_idle_unload_sec,
            )
        )
        self.quota_guard = QuotaOverlapGuard()
        self._quota_fetcher, self._guest_quota_fetcher = quota_fetcher, guest_quota_fetcher
        self._active_turns: dict[tuple[int, int, str], asyncio.Task[None]] = {}
        self._active_turn_sessions: dict[tuple[int, int, str], str] = {}
        self._active_turn_hosts: dict[tuple[int, int, str], str] = {}
        self._bg_tasks: set[asyncio.Task[None]] = set()
        self._active_voice: set[tuple[int, int]] = set()
        local_pool = WorkerPool(acp, max_live_workers=settings.max_live_workers)
        self.hosts = (
            hosts
            if hosts is not None
            else HostRegistry.from_settings(
                settings,
                local_acp=acp,
                local_pool=local_pool,
                ssh_transport_factory=ssh_transport_factory,
            )
        )
        self.guest_pool = (
            WorkerPool(guest_acp, max_live_workers=1) if guest_acp is not None else None
        )
        self.scheduler = SlotScheduler(
            admin_pool=self.hosts.local.pool,
            guest_acp=guest_acp,
            guest_pool=self.guest_pool,
            max_total_workers=settings.max_total_workers,
            guest_idle_shutdown_sec=settings.guest_idle_shutdown_sec,
        )
        self.project_index: list[str] = []
        self.drafts: dict[tuple[int, int], ProjectDraft] = _BoundedDict(64)
        self.pending_prompts: dict[
            tuple[int, int],
            tuple[
                str,
                list[Any],
                dict[str, Any] | None,
                list[dict[str, Any]],
                list[dict[str, Any]],
            ],
        ] = _BoundedDict(64)
        self.active_questions: dict[tuple[int, int], QuestionSession] = _BoundedDict(64)
        self.original_batches: dict[str, tuple[int, str, list[str]]] = {}
        self._batch_seq = 0
        self._media_groups = MediaGroupBuffer(
            self._dispatch_message_content, debounce_sec=media_group_debounce_sec
        )
        self.release_checker = (
            release_checker
            if release_checker is not None
            else ReleaseChecker(
                repo=settings.update_repo,
                state_path=settings.db_path.parent / "update_state.json",
                proxy=settings.proxy,
            )
        )
        self.update_lock = asyncio.Lock()
        self.apply_update_fn: Callable[[str], Awaitable[ApplyResult]] = (
            apply_update_fn
            if apply_update_fn is not None
            else (lambda tag: default_apply_update(self, tag))
        )
        self.restart_service_fn: Callable[[str], Awaitable[tuple[bool, str]]] = (
            restart_service_fn if restart_service_fn is not None else default_restart_service
        )
        self.update_restart_delay_sec: float = 0.5
        self.started_monotonic: float = time.monotonic()

    # -- Runtime & update helpers --
    def total_active_tasks(self) -> int:
        live_turns = sum(1 for task in self._active_turns.values() if not task.done())
        return live_turns + len(self._active_voice)

    async def reload_hosts(self) -> ReloadReport:
        return await rt.reload_hosts(self)

    def available_update_tag(self) -> str | None:
        cached = self.release_checker.cached_result()
        return cached.latest.tag_name if (cached.update_available and cached.latest) else None

    @property
    def worker_pool(self) -> WorkerPool:
        return self.hosts.local.pool

    @worker_pool.setter
    def worker_pool(self, pool: WorkerPool) -> None:
        self.hosts.local.pool = pool

    @property
    def loaded_sessions(self) -> OrderedDict[str, float]:
        return self.worker_pool.loaded_sessions

    def sync_acp_epoch(self) -> None:
        self.worker_pool.sync_epoch()

    def touch_loaded_session(self, session_id: str) -> None:
        self.worker_pool.touch(session_id)

    def register_original_batch(
        self, paths: Sequence[Path | str], *, user_id: int = 0, host_id: str = LOCAL_HOST_ID
    ) -> str:
        return rt.register_original_batch(self, paths, user_id=user_id, host_id=host_id)

    def get_original_batch_meta(
        self, key: str, *, user_id: int | None = None
    ) -> tuple[str, list[str]] | None:
        return rt.get_original_batch_meta(self, key, user_id=user_id)

    def get_original_batch(self, key: str, *, user_id: int | None = None) -> list[Path] | None:
        meta = rt.get_original_batch_meta(self, key, user_id=user_id)
        return [Path(p) for p in meta[1]] if meta is not None else None

    # -- Host & user context --
    def chat_host_id(self, chat_id: int, thread_id: int, *, user_id: int | None = None) -> str:
        if self.is_guest_user(user_id):
            return LOCAL_HOST_ID
        if (saved := self.store.get_chat_host(chat_id, thread_id)) and self.hosts.get(saved):
            return saved
        if (rec := self.store.get(chat_id, thread_id)) and self.hosts.get(rec.host_id):
            return rec.host_id
        return LOCAL_HOST_ID

    def set_chat_host_id(self, chat_id: int, thread_id: int, host_id: str) -> HostBackend:
        backend = self.hosts.require(host_id)
        self.store.set_chat_host(chat_id, thread_id, backend.host_id)
        return backend

    def backend_for_record(
        self,
        rec: SessionRecord | None,
        *,
        chat_id: int = 0,
        thread_id: int = 0,
        user_id: int | None = None,
    ) -> HostBackend:
        if self.is_guest_user(user_id):
            return self.hosts.local
        if rec is not None:
            return self.hosts.require(rec.host_id)
        return self.hosts.require(self.chat_host_id(chat_id, thread_id, user_id=user_id))

    def projects_root_for(self, host_id: str | None) -> Path:
        return Path((self.hosts.get(host_id) or self.hosts.local).transport.projects_root)

    def host_badge(self, host_id: str | None) -> str:
        if not self.hosts.is_multi_host:
            return ""
        backend = self.hosts.get(host_id)
        return backend.display_label if backend is not None else str(host_id or LOCAL_HOST_ID)

    def is_guest_user(self, user_id: int | None) -> bool:
        return user_id is not None and not self.auth.is_owner(user_id)

    def locale_for(self, user_id: int | None) -> str:
        default = normalize_locale(self.cfg.locale, default="en")
        if user_id is not None and (user := self.user_store.get_user(user_id)) and user.locale:
            return normalize_locale(user.locale, default=default)
        return default

    def toggle_user_locale(self, user_id: int) -> str:
        nxt = "en" if self.locale_for(user_id) == "ru" else "ru"
        if self.user_store.get_user(user_id) is None and self.auth.is_owner(user_id):
            self.user_store.upsert_user(user_id=user_id, role="owner")
        self.user_store.set_user_locale(user_id, nxt)
        return nxt

    def is_guest_shell_allowed(self, user_id: int | None) -> bool:
        if (
            user_id is not None
            and (user := self.user_store.get_user(user_id)) is not None
            and user.sandbox_shell is not None
        ):
            return user.sandbox_shell
        return self.cfg.guest_allow_sandbox_shell

    def guest_session_mode(self, user_id: int | None = None) -> str:
        return "guest_shell" if self.is_guest_shell_allowed(user_id) else "guest"

    def brain_root_for(self, user_id: int | None) -> Path:
        return guest_brain_root(self.cfg) if self.is_guest_user(user_id) else self.cfg.brain_root

    def guest_user_dir(self, user_id: int) -> Path:
        user_dir = self.cfg.guest_data_root / "users" / str(user_id)
        user_dir.mkdir(parents=True, exist_ok=True)
        return user_dir

    # -- Tasks, drafts, projects & inbound pipeline --
    def bind_active_turn_session(self, key: tuple[int, int], session_id: str) -> None:
        self._active_turn_sessions[(key[0], key[1], "")] = session_id

    def register_active_turn_task(
        self,
        key: tuple[int, int],
        task: asyncio.Task[None],
        *,
        session_id: str = "",
        host_id: str = LOCAL_HOST_ID,
    ) -> None:
        rt.register_active_turn_task(self, key, task, session_id=session_id, host_id=host_id)

    def spawn_bg_task(self, coro: Any) -> asyncio.Task[None]:
        return rt.spawn_bg_task(self, coro)

    async def shutdown(self) -> None:
        await rt.shutdown_controller(self)

    def active_session_ids(self, *, host_id: str | None = None) -> set[str]:
        return rt.active_session_ids(self, host_id=host_id)

    def active_turn_count(self, host_id: str) -> int:
        return rt.active_turn_count(self, host_id)

    def _is_session_bound_elsewhere(self, session_id: str, exclude: tuple[int, int]) -> bool:
        return self.store.is_session_bound_elsewhere(
            session_id, exclude_chat_id=exclude[0], exclude_thread_id=exclude[1]
        )

    async def reap_idle_workers(self) -> int:
        return await rt.reap_idle_workers(self)

    def _find_active_turn_key(
        self, chat_id: int, thread_id: int, *, session_id: str | None = None
    ) -> tuple[int, int, str] | None:
        return rt.find_active_turn_key(self, chat_id, thread_id, session_id=session_id)

    def is_turn_active(
        self, chat_id: int, thread_id: int, *, session_id: str | None = None
    ) -> bool:
        return self._find_active_turn_key(chat_id, thread_id, session_id=session_id) is not None

    def get_or_create_draft(self, chat_id: int, thread_id: int) -> ProjectDraft:
        key = (chat_id, thread_id)
        if key not in self.drafts:
            self.drafts[key] = ProjectDraft()
        return self.drafts[key]

    def cancel_draft_input(self, chat_id: int, thread_id: int) -> None:
        if (draft := self.drafts.get((chat_id, thread_id))) is not None:
            draft.awaiting_input = False

    def refresh_projects(self) -> list[str]:
        self.project_index = discover_projects(self.cfg.projects_root)
        self.hosts.local.project_cache = list(self.project_index)
        return self.project_index

    async def refresh_projects_for_host(self, host_id: str) -> tuple[list[str], bool]:
        return await rt.refresh_projects_for_host(self, host_id)

    def cached_projects_for_host(self, host_id: str) -> list[str]:
        backend = self.hosts.require(host_id)
        if backend.is_local and not backend.project_cache and self.project_index:
            return list(self.project_index)
        return list(backend.project_cache)

    def project_groups_for_host(self, host_id: str) -> list[str]:
        projects = self.cached_projects_for_host(host_id)
        if not projects and host_id == LOCAL_HOST_ID:
            projects = self.refresh_projects()
        return discover_project_groups(projects)

    def resolve_dir(self, raw: str, *, create_if_new: bool = False) -> Path:
        cand = Path(raw).expanduser()
        cand = cand if cand.is_absolute() else self.cfg.projects_root / raw
        if create_if_new and not cand.exists():
            cand.mkdir(parents=True, exist_ok=True)
        return cand

    async def handle_update(self, update: dict[str, Any]) -> None:
        await pipe.handle_update(self, update)

    async def _handle_message(self, msg: dict[str, Any], actor: ActorInfo) -> None:
        await pipe.handle_message(self, msg, actor)

    async def _dispatch_message_content(
        self,
        actor: ActorInfo,
        text: str,
        photos: list[Any],
        doc: dict[str, Any] | None,
        extra_photos: list[dict[str, Any]] | None = None,
        extra_documents: list[dict[str, Any]] | None = None,
    ) -> None:
        await pipe.dispatch_message_content(
            self, actor, text, photos, doc, extra_photos, extra_documents
        )

    async def cancel_turn(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> None:
        await pipe.cancel_turn(self, chat_id, thread_id, user_id=user_id)
