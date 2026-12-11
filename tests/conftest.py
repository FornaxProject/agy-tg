"""Global hermetic pytest fixtures isolating Settings from host env and ~/.config/agy-tg/env."""

from __future__ import annotations

import os

import pytest

from agy_tg.config import Settings


@pytest.fixture(autouse=True)
def _isolate_settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent tests from reading live host AGY_TG_* env vars or ~/.config/agy-tg/env."""
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for key in list(os.environ):
        if key.startswith("AGY_TG_"):
            monkeypatch.delenv(key, raising=False)
