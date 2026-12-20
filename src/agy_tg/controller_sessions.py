"""Session-lifecycle, auth/OAuth, guest-model, and prompt-submission facade mixin."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agy_tg import auth_flow, guest_models, oauth_handlers, session_service
from agy_tg.acp_client import AcpClient
from agy_tg.guest_runner import submit_guest_prompt
from agy_tg.owner_runner import submit_owner_prompt
from agy_tg.store import SessionRecord

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController


def _as_ctrl(obj: object) -> BridgeController:
    from agy_tg.handlers import BridgeController

    assert isinstance(obj, BridgeController)
    return obj


class ControllerSessionMixin:
    """Thin delegation methods for auth, guest model policy, sessions, and prompt submission."""

    async def notify_auth_error(self, profile: str) -> None:
        await auth_flow.notify_auth_error(_as_ctrl(self), profile)

    async def logout_oauth_profile(self, profile: str) -> None:
        await oauth_handlers.logout_oauth_profile(_as_ctrl(self), profile)

    async def revoke_user_access(self, target_uid: int) -> None:
        await auth_flow.revoke_user_access(_as_ctrl(self), target_uid)

    def resolve_model_effort_for_user(
        self, prev: SessionRecord | None, user_id: int | None
    ) -> tuple[str, str]:
        return guest_models.resolve_model_effort_for_user(_as_ctrl(self), prev, user_id)

    async def enforce_guest_model(
        self, rec: SessionRecord, user_id: int | None, *, acp: AcpClient | None = None
    ) -> SessionRecord:
        return await guest_models.enforce_guest_model(_as_ctrl(self), rec, user_id, acp=acp)

    async def sync_guest_session_model(self, target_uid: int) -> None:
        await guest_models.sync_guest_session_model(_as_ctrl(self), target_uid)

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
            _as_ctrl(self),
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
            _as_ctrl(self),
            chat_id,
            thread_id,
            announce=announce,
            user_id=user_id,
            host_id=host_id,
        )

    async def launch_blank_draft(
        self, chat_id: int, thread_id: int, msg_id: int | None, *, user_id: int | None = None
    ) -> SessionRecord:
        return await session_service.launch_blank_draft(
            _as_ctrl(self), chat_id, thread_id, msg_id, user_id=user_id
        )

    async def close_current_session(self, chat_id: int, thread_id: int) -> bool:
        return await session_service.close_current_session(_as_ctrl(self), chat_id, thread_id)

    async def resume_existing_session(
        self,
        chat_id: int,
        thread_id: int,
        target: SessionRecord,
        *,
        user_id: int | None = None,
    ) -> SessionRecord:
        return await session_service.resume_existing_session(
            _as_ctrl(self), chat_id, thread_id, target, user_id=user_id
        )

    async def ensure_session(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> SessionRecord:
        return await session_service.ensure_session(
            _as_ctrl(self), chat_id, thread_id, user_id=user_id
        )

    async def flush_pending_prompt(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> None:
        ctrl = _as_ctrl(self)
        if (pending := ctrl.pending_prompts.pop((chat_id, thread_id), None)) is not None:
            await ctrl.submit_prompt(
                chat_id,
                thread_id,
                pending[0],
                pending[1],
                document=pending[2],
                extra_photos=pending[3],
                extra_documents=pending[4],
                user_id=user_id,
            )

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
        ctrl = _as_ctrl(self)
        if ctrl.is_guest_user(user_id) and user_id is not None:
            await submit_guest_prompt(
                ctrl,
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
            ctrl,
            chat_id=chat_id,
            thread_id=thread_id,
            text=text,
            photos=photos,
            document=document,
            extra_photos=extra_photos,
            extra_documents=extra_documents,
            user_id=user_id,
        )
