"""Telegram update controller connecting chats/topics to Antigravity ACP sessions."""

from __future__ import annotations

import asyncio
import contextlib
from collections import OrderedDict
from collections.abc import Awaitable, Callable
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
from agy_tg.commands import discover_projects
from agy_tg.config import Settings
from agy_tg.guest_runner import submit_guest_prompt
from agy_tg.i18n import normalize_locale, t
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
from agy_tg.user_store import UserStore
from agy_tg.voice import VoiceTranscriber, extract_voice_payload, transcribe_telegram_voice
from agy_tg.worker_pool import WorkerPool

log = structlog.get_logger(__name__)
Screen = tuple[str, dict[str, Any]]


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
        self._active_turns: dict[tuple[int, int], asyncio.Task[None]] = {}
        self._active_turn_sessions: dict[tuple[int, int], str] = {}
        self._bg_tasks: set[asyncio.Task[None]] = set()
        self._active_voice: set[tuple[int, int]] = set()
        self.worker_pool = WorkerPool(acp, max_live_workers=settings.max_live_workers)
        self.guest_pool = (
            WorkerPool(guest_acp, max_live_workers=1) if guest_acp is not None else None
        )
        self.scheduler = SlotScheduler(
            admin_pool=self.worker_pool,
            guest_acp=guest_acp,
            guest_pool=self.guest_pool,
            max_total_workers=settings.max_total_workers,
            guest_idle_shutdown_sec=settings.guest_idle_shutdown_sec,
        )
        self.project_index: list[str] = []
        self.drafts: dict[tuple[int, int], ProjectDraft] = {}
        self.pending_prompts: dict[
            tuple[int, int], tuple[str, list[Any], dict[str, Any] | None]
        ] = {}
        self.active_questions: dict[tuple[int, int], QuestionSession] = {}
        self.original_batches: dict[str, tuple[int, list[Path]]] = {}
        self._batch_seq = 0

    def register_original_batch(self, paths: list[Path], *, user_id: int = 0) -> str:
        self._batch_seq += 1
        key = str(self._batch_seq)
        self.original_batches[key] = (user_id, list(paths))
        while len(self.original_batches) > 30:
            self.original_batches.pop(next(iter(self.original_batches)), None)
        return CB_ART.encode("orig", key)

    def get_original_batch(self, key: str, *, user_id: int | None = None) -> list[Path] | None:
        if (entry := self.original_batches.get(key)) is None:
            return None
        owner_uid, paths = entry
        if user_id is not None and not self.auth.is_owner(user_id) and owner_uid != user_id:
            return None
        return paths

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
        self._active_turn_sessions[key] = session_id

    def register_active_turn_task(self, key: tuple[int, int], task: asyncio.Task[None]) -> None:
        self._active_turns[key] = task

        def _cleanup(done: asyncio.Task[None]) -> None:
            if not done.cancelled() and (exc := done.exception()) is not None:
                log.warning("active_turn_unhandled_error", error=type(exc).__name__)
            if self._active_turns.get(key) is task:
                self._active_turns.pop(key, None)
                self._active_turn_sessions.pop(key, None)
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

    def active_session_ids(self) -> set[str]:
        active: set[str] = set()
        for key, task in self._active_turns.items():
            if not task.done():
                if (sid := self._active_turn_sessions.get(key)) is not None:
                    active.add(sid)
                elif (rec := self.store.get(key[0], key[1])) is not None:
                    active.add(rec.session_id)
        return active

    def _is_session_bound_elsewhere(self, session_id: str, exclude: tuple[int, int]) -> bool:
        return self.store.is_session_bound_elsewhere(
            session_id, exclude_chat_id=exclude[0], exclude_thread_id=exclude[1]
        )

    async def reap_idle_workers(self) -> int:
        active = self.active_session_ids()
        evicted = await self.worker_pool.reap_idle(
            active_ids=active, idle_ttl_sec=self.cfg.worker_idle_ttl_sec
        )
        if self.guest_pool is not None:
            evicted += await self.guest_pool.reap_idle(
                active_ids=active, idle_ttl_sec=self.cfg.worker_idle_ttl_sec
            )
        await self.scheduler.maybe_shutdown_idle_guest(active_ids=active)
        await self.oauth.cleanup_expired()
        self.voice.maybe_unload_idle()
        return evicted

    def is_turn_active(self, chat_id: int, thread_id: int) -> bool:
        task = self._active_turns.get((chat_id, thread_id))
        return task is not None and not task.done()

    def get_or_create_draft(self, chat_id: int, thread_id: int) -> ProjectDraft:
        return self.drafts.setdefault((chat_id, thread_id), ProjectDraft())

    def cancel_draft_input(self, chat_id: int, thread_id: int) -> None:
        if (draft := self.drafts.get((chat_id, thread_id))) is not None:
            draft.awaiting_input = False

    def refresh_projects(self) -> list[str]:
        self.project_index = discover_projects(self.cfg.projects_root)
        return self.project_index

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

    def build_menu_screen(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> Screen:
        return screen_builders.build_menu_screen(self, chat_id, thread_id, user_id=user_id)

    def build_projects_screen(
        self, *, group: str = "all", page: int = 0, user_id: int | None = None
    ) -> Screen:
        return screen_builders.build_projects_screen(self, group=group, page=page, user_id=user_id)

    def build_sessions_screen(
        self, chat_id: int, thread_id: int, *, page: int = 0, user_id: int | None = None
    ) -> Screen:
        return screen_builders.build_sessions_screen(
            self, chat_id, thread_id, page=page, user_id=user_id
        )

    async def get_available_models(self) -> list[ModelChoice]:
        return await screen_builders.get_available_models(self)

    async def build_models_screen(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> Screen:
        return await screen_builders.build_models_screen(self, chat_id, thread_id, user_id=user_id)

    async def build_efforts_screen(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> Screen:
        return await screen_builders.build_efforts_screen(self, chat_id, thread_id, user_id=user_id)

    async def _fetch_quota_rows(self) -> list[QuotaRow]:
        if self._quota_fetcher is not None:
            return await self._quota_fetcher()
        return await fetch_quota(self.cfg.agy_bin)

    async def fetch_guest_quota_rows(self) -> list[QuotaRow]:
        if self._guest_quota_fetcher is not None:
            return await self._guest_quota_fetcher()
        return await self._fetch_quota_rows()

    async def build_quota_screen(self, *, user_id: int | None = None) -> Screen:
        return await screen_builders.build_quota_screen(self, user_id=user_id)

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
    ) -> None:
        chat_id, thread_id, uid = actor.chat_id, actor.thread_id, actor.user_id
        is_owner = self.auth.is_owner(uid)
        if (
            not photos
            and doc is None
            and await dispatch_reply_button(self, chat_id, thread_id, text, user_id=uid)
        ):
            return
        if text.startswith("/"):
            head = text.split()[0]
            cmd = head.split("@")[0].lower()
            if await dispatch_command(
                self, chat_id, thread_id, cmd, text[len(head) :].strip(), user_id=uid
            ):
                return
        if text and not photos and doc is None:
            if await dispatch_question_custom_input(self, chat_id, thread_id, text, user_id=uid):
                return
            if is_owner and await dispatch_draft_input(self, chat_id, thread_id, text, user_id=uid):
                return
        if text or photos or doc is not None:
            self.active_questions.pop((chat_id, thread_id), None)
            if is_owner and self.store.get(chat_id, thread_id) is None:
                self.pending_prompts[(chat_id, thread_id)] = (text, photos, doc)
                screen = render_unassigned_prompt(
                    text, has_photo=bool(photos or doc), locale=self.locale_for(uid)
                )
                await self.send_screen(chat_id, thread_id, screen)
                return
            await self.submit_prompt(chat_id, thread_id, text, photos, document=doc, user_id=uid)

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
        )

    async def open_chat_session(
        self, chat_id: int, thread_id: int, *, announce: bool = True, user_id: int | None = None
    ) -> SessionRecord:
        return await session_service.open_chat_session(
            self, chat_id, thread_id, announce=announce, user_id=user_id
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
                chat_id, thread_id, pending[0], pending[1], document=pending[2], user_id=user_id
            )

    async def cancel_turn(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> None:
        key = (chat_id, thread_id)
        rec = self.store.get(chat_id, thread_id)
        loc = self.locale_for(user_id if user_id is not None else (rec.user_id if rec else None))
        task = self._active_turns.get(key)
        if task is None or task.done():
            await send_topic_message(
                self.tg, chat_id, t("common.no_active_turn", locale=loc), thread_id=thread_id
            )
            return
        active_sid = self._active_turn_sessions.get(key)
        if active_sid is not None:
            is_guest = (
                self.is_guest_user(rec.user_id) if rec is not None else self.is_guest_user(user_id)
            )
            target = self.guest_acp if self.guest_acp and is_guest else self.acp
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
            )
            return
        await submit_owner_prompt(
            self,
            chat_id=chat_id,
            thread_id=thread_id,
            text=text,
            photos=photos,
            document=document,
            user_id=user_id,
        )
