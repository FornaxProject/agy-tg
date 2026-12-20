"""Telegram update controller connecting chats/topics to Antigravity ACP sessions."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import structlog

from agy_tg import auth_flow, guest_models, oauth_handlers, screen_builders, session_service
from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import ModelChoice
from agy_tg.artifacts import CB_ART
from agy_tg.attachments import guest_brain_root
from agy_tg.auth import ActorInfo, AuthManager, extract_actor
from agy_tg.callbacks import dispatch_callback
from agy_tg.commands import discover_project_groups, discover_projects
from agy_tg.config import Settings
from agy_tg.guest_runner import submit_guest_prompt
from agy_tg.host_registry import HostBackend, HostRegistry, ReloadReport, TransportFactory
from agy_tg.host_types import LOCAL_HOST_ID
from agy_tg.i18n import normalize_locale, t
from agy_tg.media_group import MediaGroupBuffer
from agy_tg.oauth_flow import OAuthLoginManager
from agy_tg.owner_runner import submit_owner_prompt
from agy_tg.project_blank import ProjectDraft
from agy_tg.questions import QuestionSession, dispatch_question_custom_input
from agy_tg.quota import QuotaRow, fetch_quota
from agy_tg.quota_guard import QuotaOverlapGuard
from agy_tg.render import send_topic_message
from agy_tg.screen_router import dispatch_command, dispatch_draft_input, dispatch_reply_button
from agy_tg.slot_scheduler import SlotScheduler
from agy_tg.store import SessionRecord, SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.ui_blank import render_unassigned_prompt
from agy_tg.updater_apply import ApplyResult
from agy_tg.updater_callbacks import default_apply_update, default_restart_service
from agy_tg.updater_check import ReleaseChecker
from agy_tg.user_store import UserStore
from agy_tg.voice import VoiceTranscriber, extract_voice_payload, transcribe_telegram_voice
from agy_tg.worker_pool import WorkerPool

log = structlog.get_logger(__name__)
Screen = tuple[str, dict[str, Any]]


class _BoundedDict[K, V](dict[K, V]):
    """LRU-ordered dict with a fixed ceiling to bound abandoned UI state in RAM."""

    def __init__(self, maxlen: int = 64) -> None:
        super().__init__()
        self._maxlen = max(1, maxlen)

    def __setitem__(self, key: K, value: V) -> None:
        if key in self:
            super().__delitem__(key)
        super().__setitem__(key, value)
        while len(self) > self._maxlen:
            self.pop(next(iter(self)), None)


class BridgeController:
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

    def total_active_tasks(self) -> int:
        """Return total count of currently running turns (all hosts/guests) and voice tasks."""
        live_turns = sum(1 for task in self._active_turns.values() if not task.done())
        return live_turns + len(self._active_voice)

    async def reload_hosts(self) -> ReloadReport:
        """Hot-reload `hosts.toml` without disrupting hosts with active turns."""
        active_hosts = {
            hid
            for tkey, hid in self._active_turn_hosts.items()
            if (task := self._active_turns.get(tkey)) is not None and not task.done()
        }
        return await self.hosts.reload_from_settings(self.cfg, active_turn_hosts=active_hosts)

    def available_update_tag(self) -> str | None:
        """Return cached newer GitHub release tag if one is known, else None."""
        cached = self.release_checker.cached_result()
        if cached.update_available and cached.latest is not None:
            return cached.latest.tag_name
        return None

    @property
    def worker_pool(self) -> WorkerPool:
        return self.hosts.local.pool

    @worker_pool.setter
    def worker_pool(self, pool: WorkerPool) -> None:
        self.hosts.local.pool = pool

    def register_original_batch(
        self,
        paths: Sequence[Path | str],
        *,
        user_id: int = 0,
        host_id: str = LOCAL_HOST_ID,
    ) -> str:
        self._batch_seq += 1
        key = str(self._batch_seq)
        self.original_batches[key] = (user_id, host_id, [str(p) for p in paths])
        while len(self.original_batches) > 30:
            self.original_batches.pop(next(iter(self.original_batches)), None)
        return CB_ART.encode("orig", key)

    def get_original_batch_meta(
        self, key: str, *, user_id: int | None = None
    ) -> tuple[str, list[str]] | None:
        if (entry := self.original_batches.get(key)) is None:
            return None
        owner_uid, host_id, paths = entry
        if user_id is not None and not self.auth.is_owner(user_id) and owner_uid != user_id:
            return None
        return (host_id, paths)

    def get_original_batch(self, key: str, *, user_id: int | None = None) -> list[Path] | None:
        meta = self.get_original_batch_meta(key, user_id=user_id)
        return [Path(p) for p in meta[1]] if meta is not None else None

    def chat_host_id(self, chat_id: int, thread_id: int, *, user_id: int | None = None) -> str:
        """Return effective default host_id for a chat/topic (guests are always local)."""
        if self.is_guest_user(user_id):
            return LOCAL_HOST_ID
        saved = self.store.get_chat_host(chat_id, thread_id)
        if saved and self.hosts.get(saved) is not None:
            return saved
        rec = self.store.get(chat_id, thread_id)
        if rec is not None and self.hosts.get(rec.host_id) is not None:
            return rec.host_id
        return LOCAL_HOST_ID

    def set_chat_host_id(self, chat_id: int, thread_id: int, host_id: str) -> HostBackend:
        """Persist default execution host_id for new sessions in (chat_id, thread_id)."""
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
        """Resolve HostBackend for a session or chat default (fail-closed local for guests)."""
        if self.is_guest_user(user_id):
            return self.hosts.local
        if rec is not None:
            return self.hosts.require(rec.host_id)
        return self.hosts.require(self.chat_host_id(chat_id, thread_id, user_id=user_id))

    def projects_root_for(self, host_id: str | None) -> Path:
        """Return projects_root Path for formatting session labels on host_id."""
        backend = self.hosts.get(host_id) or self.hosts.local
        return Path(backend.transport.projects_root)

    def host_badge(self, host_id: str | None) -> str:
        """Return compact host label when multi-host mode is active, else empty string."""
        if not self.hosts.is_multi_host:
            return ""
        backend = self.hosts.get(host_id)
        return backend.display_label if backend is not None else str(host_id or LOCAL_HOST_ID)

    def is_guest_user(self, user_id: int | None) -> bool:
        return user_id is not None and not self.auth.is_owner(user_id)

    def locale_for(self, user_id: int | None) -> str:
        default = normalize_locale(self.cfg.locale, default="en")
        if user_id is not None:
            user = self.user_store.get_user(user_id)
            if user is not None and user.locale:
                return normalize_locale(user.locale, default=default)
        return default

    def toggle_user_locale(self, user_id: int) -> str:
        current = self.locale_for(user_id)
        nxt = "en" if current == "ru" else "ru"
        if self.user_store.get_user(user_id) is None and self.auth.is_owner(user_id):
            self.user_store.upsert_user(user_id=user_id, role="owner")
        self.user_store.set_user_locale(user_id, nxt)
        return nxt

    def is_guest_shell_allowed(self, user_id: int | None) -> bool:
        if user_id is not None:
            user = self.user_store.get_user(user_id)
            if user is not None and user.sandbox_shell is not None:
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
        tkey = (key[0], key[1], session_id)
        self._active_turns[tkey] = task
        self._active_turn_hosts[tkey] = host_id
        if session_id:
            self._active_turn_sessions[tkey] = session_id

        def _cleanup(done: asyncio.Task[None]) -> None:
            if not done.cancelled() and (exc := done.exception()) is not None:
                log.warning("active_turn_unhandled_error", error=type(exc).__name__)
            if self._active_turns.get(tkey) is task:
                self._active_turns.pop(tkey, None)
                self._active_turn_sessions.pop(tkey, None)
                self._active_turn_hosts.pop(tkey, None)
            self.scheduler.notify_turn_finished()

        task.add_done_callback(_cleanup)

    def spawn_bg_task(self, coro: Any) -> asyncio.Task[None]:
        """Track a background coroutine and consume any unhandled exception."""
        task: asyncio.Task[None] = asyncio.create_task(coro)
        self._bg_tasks.add(task)

        def _done(t_done: asyncio.Task[None]) -> None:
            self._bg_tasks.discard(t_done)
            if not t_done.cancelled() and (exc := t_done.exception()) is not None:
                log.warning("bg_task_unhandled_error", error=type(exc).__name__)

        task.add_done_callback(_done)
        return task

    async def shutdown(self) -> None:
        """Cancel and await all active turns, background tasks, and pending OAuth logins."""
        await self._media_groups.close()
        pending: list[asyncio.Task[None]] = [
            t_item
            for t_item in (*self._active_turns.values(), *self._bg_tasks)
            if not t_item.done()
        ]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await self.oauth.close_all()

    @property
    def loaded_sessions(self) -> OrderedDict[str, float]:
        return self.worker_pool.loaded_sessions

    def sync_acp_epoch(self) -> None:
        self.worker_pool.sync_epoch()

    def touch_loaded_session(self, session_id: str) -> None:
        self.worker_pool.touch(session_id)

    def active_session_ids(self, *, host_id: str | None = None) -> set[str]:
        active: set[str] = set()
        for tkey, task in self._active_turns.items():
            if task.done():
                continue
            if host_id is not None and self._active_turn_hosts.get(tkey, LOCAL_HOST_ID) != host_id:
                continue
            if tkey[2]:
                active.add(tkey[2])
            elif (sid := self._active_turn_sessions.get(tkey)) is not None:
                active.add(sid)
            elif (rec := self.store.get(tkey[0], tkey[1])) is not None:
                active.add(rec.session_id)
        return active

    def active_turn_count(self, host_id: str) -> int:
        """Return count of currently running turns on host_id."""
        return sum(
            1
            for tkey, task in self._active_turns.items()
            if not task.done() and self._active_turn_hosts.get(tkey, LOCAL_HOST_ID) == host_id
        )

    def _is_session_bound_elsewhere(self, session_id: str, exclude: tuple[int, int]) -> bool:
        return self.store.is_session_bound_elsewhere(
            session_id, exclude_chat_id=exclude[0], exclude_thread_id=exclude[1]
        )

    async def reap_idle_workers(self) -> int:
        evicted = 0
        for backend in self.hosts.all_hosts():
            host_active = self.active_session_ids(host_id=backend.host_id)
            evicted += await backend.pool.reap_idle(
                active_ids=host_active, idle_ttl_sec=self.cfg.worker_idle_ttl_sec
            )
        local_active = self.active_session_ids(host_id=LOCAL_HOST_ID)
        if self.guest_pool is not None:
            evicted += await self.guest_pool.reap_idle(
                active_ids=local_active, idle_ttl_sec=self.cfg.worker_idle_ttl_sec
            )
        await self.scheduler.maybe_shutdown_idle_guest(active_ids=local_active)
        await self.oauth.cleanup_expired()
        self.voice.maybe_unload_idle()
        return evicted

    def _find_active_turn_key(
        self, chat_id: int, thread_id: int, *, session_id: str | None = None
    ) -> tuple[int, int, str] | None:
        if session_id is not None:
            cand = (chat_id, thread_id, session_id)
            task = self._active_turns.get(cand)
            return cand if task is not None and not task.done() else None
        rec = self.store.get(chat_id, thread_id)
        candidates: list[tuple[int, int, str]] = []
        if rec is not None:
            candidates.append((chat_id, thread_id, rec.session_id))
        candidates.append((chat_id, thread_id, ""))
        for cand in candidates:
            task = self._active_turns.get(cand)
            if task is not None and not task.done():
                return cand
        return None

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
        """Fetch project list for host_id; fall back to cached list if remote host is offline."""
        backend = self.hosts.require(host_id)
        try:
            projects = await backend.transport.list_projects()
        except Exception as exc:
            backend.mark_offline(str(exc))
            return (list(backend.project_cache), False)
        backend.project_cache = list(projects)
        backend.mark_online()
        if backend.is_local:
            self.project_index = list(projects)
        return (projects, True)

    def cached_projects_for_host(self, host_id: str) -> list[str]:
        backend = self.hosts.require(host_id)
        if backend.is_local and not backend.project_cache and self.project_index:
            return list(self.project_index)
        return list(backend.project_cache)

    def project_groups_for_host(self, host_id: str) -> list[str]:
        """Return dynamically discovered 1-level project group names for `host_id`."""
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

    # -- Screen builders & quota fetchers --
    def build_artifacts_screen(
        self, chat_id: int, thread_id: int, *, page: int = 0, user_id: int | None = None
    ) -> Screen:
        return screen_builders.build_artifacts_screen(
            self, chat_id, thread_id, page=page, user_id=user_id
        )

    async def build_artifacts_screen_async(
        self, chat_id: int, thread_id: int, *, page: int = 0, user_id: int | None = None
    ) -> Screen:
        return await screen_builders.build_artifacts_screen_async(
            self, chat_id, thread_id, page=page, user_id=user_id
        )

    def build_menu_screen(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> Screen:
        return screen_builders.build_menu_screen(self, chat_id, thread_id, user_id=user_id)

    def build_projects_screen(
        self, *, group: str = "all", page: int = 0, user_id: int | None = None
    ) -> Screen:
        return screen_builders.build_projects_screen(self, group=group, page=page, user_id=user_id)

    async def build_projects_screen_async(
        self,
        chat_id: int,
        thread_id: int,
        *,
        group: str = "all",
        page: int = 0,
        user_id: int | None = None,
    ) -> Screen:
        return await screen_builders.build_projects_screen_async(
            self, chat_id, thread_id, group=group, page=page, user_id=user_id
        )

    def build_sessions_screen(
        self, chat_id: int, thread_id: int, *, page: int = 0, user_id: int | None = None
    ) -> Screen:
        return screen_builders.build_sessions_screen(
            self, chat_id, thread_id, page=page, user_id=user_id
        )

    async def get_available_models(self, *, host_id: str = LOCAL_HOST_ID) -> list[ModelChoice]:
        return await screen_builders.get_available_models(self, host_id=host_id)

    async def build_models_screen(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> Screen:
        return await screen_builders.build_models_screen(self, chat_id, thread_id, user_id=user_id)

    async def build_efforts_screen(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> Screen:
        return await screen_builders.build_efforts_screen(self, chat_id, thread_id, user_id=user_id)

    async def _fetch_quota_rows(self, *, host_id: str = LOCAL_HOST_ID) -> list[QuotaRow]:
        if host_id == LOCAL_HOST_ID and self._quota_fetcher is not None:
            return await self._quota_fetcher()
        backend = self.hosts.require(host_id)
        if backend.is_local:
            return await fetch_quota(self.cfg.agy_bin)
        return await backend.transport.fetch_quota()

    async def fetch_guest_quota_rows(self) -> list[QuotaRow]:
        if self._guest_quota_fetcher is not None:
            return await self._guest_quota_fetcher()
        return await self._fetch_quota_rows(host_id=LOCAL_HOST_ID)

    async def build_quota_screen(
        self,
        *,
        user_id: int | None = None,
        host_id: str | None = None,
        chat_id: int = 0,
        thread_id: int = 0,
    ) -> Screen:
        return await screen_builders.build_quota_screen(
            self, user_id=user_id, host_id=host_id, chat_id=chat_id, thread_id=thread_id
        )

    async def send_screen(self, chat_id: int, thread_id: int, screen: Screen) -> None:
        await send_topic_message(
            self.tg, chat_id, screen[0], thread_id=thread_id, reply_markup=screen[1]
        )

    # -- Auth, OAuth & Update dispatch --
    async def handle_update(self, update: dict[str, Any]) -> None:
        actor = extract_actor(update)
        if actor is None:
            return
        if not self.auth.can_use_chat(actor):
            if isinstance(msg := update.get("message"), dict) and actor.chat_type == "private":
                await auth_flow.handle_unauthenticated_dm(
                    self, actor, str(msg.get("text") or "").strip()
                )
            return
        if isinstance(cb := update.get("callback_query"), dict):
            await dispatch_callback(self, cb, actor_uid=actor.user_id)
        elif isinstance(msg := update.get("message"), dict):
            await self._handle_message(msg, actor)

    async def notify_auth_error(self, profile: str) -> None:
        await auth_flow.notify_auth_error(self, profile)

    async def logout_oauth_profile(self, profile: str) -> None:
        await oauth_handlers.logout_oauth_profile(self, profile)

    async def revoke_user_access(self, target_uid: int) -> None:
        await auth_flow.revoke_user_access(self, target_uid)

    async def _handle_message(self, msg: dict[str, Any], actor: ActorInfo) -> None:
        chat_id, thread_id, uid = actor.chat_id, actor.thread_id, actor.user_id
        is_owner = self.auth.is_owner(uid)
        text = str(msg.get("text") or msg.get("caption") or "").strip()
        if is_owner and self.oauth.is_active(chat_id, thread_id) and text:
            await oauth_handlers.handle_oauth_reply(
                self, msg, chat_id, thread_id, text, user_id=uid
            )
            return
        photos: list[Any] = raw_p if isinstance(raw_p := msg.get("photo"), list) else []
        doc: dict[str, Any] | None = (
            raw_d if isinstance(raw_d := msg.get("document"), dict) else None
        )
        media_group_id = msg.get("media_group_id")
        if isinstance(media_group_id, str) and media_group_id and (photos or doc is not None):
            self._media_groups.add(
                actor=actor,
                media_group_id=media_group_id,
                text=text,
                photos=photos,
                document=doc,
            )
            return
        if extract_voice_payload(msg) is not None:
            vkey = (chat_id, thread_id)
            if vkey in self._active_voice:
                return
            self._active_voice.add(vkey)

            async def _run_voice() -> None:
                try:
                    transcript = await transcribe_telegram_voice(
                        self, msg, chat_id, thread_id, user_id=uid
                    )
                    combined = (
                        f"{text}\n\n{transcript}" if (text and transcript) else (transcript or text)
                    )
                    if not combined and not photos and doc is None:
                        return
                    await self._dispatch_message_content(actor, combined, photos, doc)
                finally:
                    self._active_voice.discard(vkey)

            self.spawn_bg_task(_run_voice())
            return
        await self._dispatch_message_content(actor, text, photos, doc)

    async def _dispatch_message_content(
        self,
        actor: ActorInfo,
        text: str,
        photos: list[Any],
        doc: dict[str, Any] | None,
        extra_photos: list[dict[str, Any]] | None = None,
        extra_documents: list[dict[str, Any]] | None = None,
    ) -> None:
        chat_id, thread_id, uid = actor.chat_id, actor.thread_id, actor.user_id
        is_owner = self.auth.is_owner(uid)
        has_media = bool(photos or doc is not None or extra_photos or extra_documents)
        if not has_media and await dispatch_reply_button(
            self, chat_id, thread_id, text, user_id=uid
        ):
            return
        if text.startswith("/"):
            head = text.split()[0]
            cmd = head.split("@")[0].lower()
            if await dispatch_command(
                self, chat_id, thread_id, cmd, text[len(head) :].strip(), user_id=uid
            ):
                return
        if text and not has_media:
            if await dispatch_question_custom_input(self, chat_id, thread_id, text, user_id=uid):
                return
            if is_owner and await dispatch_draft_input(self, chat_id, thread_id, text, user_id=uid):
                return
        if text or has_media:
            self.active_questions.pop((chat_id, thread_id), None)
            if is_owner and self.store.get(chat_id, thread_id) is None:
                self.pending_prompts[(chat_id, thread_id)] = (
                    text,
                    photos,
                    doc,
                    list(extra_photos or ()),
                    list(extra_documents or ()),
                )
                screen = render_unassigned_prompt(
                    text, has_photo=has_media, locale=self.locale_for(uid)
                )
                await self.send_screen(chat_id, thread_id, screen)
                return
            await self.submit_prompt(
                chat_id,
                thread_id,
                text,
                photos,
                document=doc,
                extra_photos=extra_photos,
                extra_documents=extra_documents,
                user_id=uid,
            )

    # -- Session lifecycle delegates --
    def resolve_model_effort_for_user(
        self, prev: SessionRecord | None, user_id: int | None
    ) -> tuple[str, str]:
        return guest_models.resolve_model_effort_for_user(self, prev, user_id)

    async def enforce_guest_model(
        self, rec: SessionRecord, user_id: int | None, *, acp: AcpClient | None = None
    ) -> SessionRecord:
        return await guest_models.enforce_guest_model(self, rec, user_id, acp=acp)

    async def sync_guest_session_model(self, target_uid: int) -> None:
        await guest_models.sync_guest_session_model(self, target_uid)

    async def open_new_session(
        self,
        chat_id: int,
        thread_id: int,
        cwd: str,
        extra_dirs: tuple[str, ...],
        *,
        mode: str = "project",
        title: str | None = None,
        announce: bool = True,
        user_id: int | None = None,
        host_id: str | None = None,
    ) -> SessionRecord:
        return await session_service.open_new_session(
            self,
            chat_id,
            thread_id,
            cwd,
            extra_dirs,
            mode=mode,
            title=title,
            announce=announce,
            user_id=user_id,
            host_id=host_id,
        )

    async def open_chat_session(
        self,
        chat_id: int,
        thread_id: int,
        *,
        announce: bool = True,
        user_id: int | None = None,
        host_id: str | None = None,
    ) -> SessionRecord:
        return await session_service.open_chat_session(
            self, chat_id, thread_id, announce=announce, user_id=user_id, host_id=host_id
        )

    async def launch_blank_draft(
        self,
        chat_id: int,
        thread_id: int,
        msg_id: int | None,
        *,
        user_id: int | None = None,
    ) -> SessionRecord:
        return await session_service.launch_blank_draft(
            self, chat_id, thread_id, msg_id, user_id=user_id
        )

    async def flush_pending_prompt(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> None:
        if (pending := self.pending_prompts.pop((chat_id, thread_id), None)) is not None:
            await self.submit_prompt(
                chat_id,
                thread_id,
                pending[0],
                pending[1],
                document=pending[2],
                extra_photos=pending[3],
                extra_documents=pending[4],
                user_id=user_id,
            )

    async def cancel_turn(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> None:
        rec = self.store.get(chat_id, thread_id)
        loc = self.locale_for(user_id if user_id is not None else (rec.user_id if rec else None))
        tkey = self._find_active_turn_key(chat_id, thread_id)
        task = self._active_turns.get(tkey) if tkey is not None else None
        if tkey is None or task is None or task.done():
            await send_topic_message(
                self.tg, chat_id, t("common.no_active_turn", locale=loc), thread_id=thread_id
            )
            return
        active_sid = tkey[2] or self._active_turn_sessions.get(tkey)
        if active_sid:
            is_guest = (
                self.is_guest_user(rec.user_id) if rec is not None else self.is_guest_user(user_id)
            )
            if self.guest_acp and is_guest:
                target = self.guest_acp
            else:
                turn_host = self._active_turn_hosts.get(tkey, rec.host_id if rec else LOCAL_HOST_ID)
                target = (self.hosts.get(turn_host) or self.hosts.local).acp
            with contextlib.suppress(Exception):
                await target.cancel(active_sid)
        else:
            task.cancel()
        await send_topic_message(
            self.tg, chat_id, t("common.stopping_turn", locale=loc), thread_id=thread_id
        )

    async def close_current_session(self, chat_id: int, thread_id: int) -> bool:
        return await session_service.close_current_session(self, chat_id, thread_id)

    async def resume_existing_session(
        self, chat_id: int, thread_id: int, target: SessionRecord, *, user_id: int | None = None
    ) -> SessionRecord:
        return await session_service.resume_existing_session(
            self, chat_id, thread_id, target, user_id=user_id
        )

    async def ensure_session(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> SessionRecord:
        return await session_service.ensure_session(self, chat_id, thread_id, user_id=user_id)

    async def submit_prompt(
        self,
        chat_id: int,
        thread_id: int,
        text: str,
        photos: list[Any],
        *,
        document: dict[str, Any] | None = None,
        extra_photos: list[dict[str, Any]] | None = None,
        extra_documents: list[dict[str, Any]] | None = None,
        user_id: int | None = None,
    ) -> None:
        if self.is_guest_user(user_id) and user_id is not None:
            await submit_guest_prompt(
                self,
                chat_id=chat_id,
                thread_id=thread_id,
                user_id=user_id,
                text=text,
                photos=photos,
                document=document,
                extra_photos=extra_photos,
                extra_documents=extra_documents,
            )
            return
        await submit_owner_prompt(
            self,
            chat_id=chat_id,
            thread_id=thread_id,
            text=text,
            photos=photos,
            document=document,
            extra_photos=extra_photos,
            extra_documents=extra_documents,
            user_id=user_id,
        )
