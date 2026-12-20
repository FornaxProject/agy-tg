"""Screen-builder and quota-fetcher facade mixin for `BridgeController`."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agy_tg import screen_builders
from agy_tg.acp_types import ModelChoice
from agy_tg.host_types import LOCAL_HOST_ID
from agy_tg.quota import QuotaRow, fetch_quota
from agy_tg.render import send_topic_message

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

Screen = tuple[str, dict[str, Any]]


def _as_ctrl(obj: object) -> BridgeController:
    from agy_tg.handlers import BridgeController

    assert isinstance(obj, BridgeController)
    return obj


class ControllerScreenMixin:
    """Thin delegation methods shared by `BridgeController` for Telegram screens and quotas."""

    def build_artifacts_screen(
        self, chat_id: int, thread_id: int, *, page: int = 0, user_id: int | None = None
    ) -> Screen:
        return screen_builders.build_artifacts_screen(
            _as_ctrl(self), chat_id, thread_id, page=page, user_id=user_id
        )

    async def build_artifacts_screen_async(
        self, chat_id: int, thread_id: int, *, page: int = 0, user_id: int | None = None
    ) -> Screen:
        return await screen_builders.build_artifacts_screen_async(
            _as_ctrl(self), chat_id, thread_id, page=page, user_id=user_id
        )

    def build_menu_screen(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> Screen:
        return screen_builders.build_menu_screen(
            _as_ctrl(self), chat_id, thread_id, user_id=user_id
        )

    def build_projects_screen(
        self, *, group: str = "all", page: int = 0, user_id: int | None = None
    ) -> Screen:
        return screen_builders.build_projects_screen(
            _as_ctrl(self), group=group, page=page, user_id=user_id
        )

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
            _as_ctrl(self), chat_id, thread_id, group=group, page=page, user_id=user_id
        )

    def build_sessions_screen(
        self, chat_id: int, thread_id: int, *, page: int = 0, user_id: int | None = None
    ) -> Screen:
        return screen_builders.build_sessions_screen(
            _as_ctrl(self), chat_id, thread_id, page=page, user_id=user_id
        )

    async def get_available_models(self, *, host_id: str = LOCAL_HOST_ID) -> list[ModelChoice]:
        return await screen_builders.get_available_models(_as_ctrl(self), host_id=host_id)

    async def build_models_screen(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> Screen:
        return await screen_builders.build_models_screen(
            _as_ctrl(self), chat_id, thread_id, user_id=user_id
        )

    async def build_efforts_screen(
        self, chat_id: int, thread_id: int, *, user_id: int | None = None
    ) -> Screen:
        return await screen_builders.build_efforts_screen(
            _as_ctrl(self), chat_id, thread_id, user_id=user_id
        )

    async def _fetch_quota_rows(self, *, host_id: str = LOCAL_HOST_ID) -> list[QuotaRow]:
        ctrl = _as_ctrl(self)
        if host_id == LOCAL_HOST_ID and ctrl._quota_fetcher is not None:
            return await ctrl._quota_fetcher()
        backend = ctrl.hosts.require(host_id)
        if backend.is_local:
            return await fetch_quota(ctrl.cfg.agy_bin)
        return await backend.transport.fetch_quota()

    async def fetch_guest_quota_rows(self) -> list[QuotaRow]:
        ctrl = _as_ctrl(self)
        if ctrl._guest_quota_fetcher is not None:
            return await ctrl._guest_quota_fetcher()
        return await ctrl._fetch_quota_rows(host_id=LOCAL_HOST_ID)

    async def build_quota_screen(
        self,
        *,
        user_id: int | None = None,
        host_id: str | None = None,
        chat_id: int = 0,
        thread_id: int = 0,
    ) -> Screen:
        return await screen_builders.build_quota_screen(
            _as_ctrl(self), user_id=user_id, host_id=host_id, chat_id=chat_id, thread_id=thread_id
        )

    async def send_screen(self, chat_id: int, thread_id: int, screen: Screen) -> None:
        ctrl = _as_ctrl(self)
        await send_topic_message(
            ctrl.tg, chat_id, screen[0], thread_id=thread_id, reply_markup=screen[1]
        )
