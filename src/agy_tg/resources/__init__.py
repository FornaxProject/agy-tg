"""Bundled package data (localized bot profiles and avatar image)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from importlib.resources import as_file, files
from pathlib import Path

from agy_tg.tg_kit.profile import BotProfile, load_bot_profile


@contextmanager
def open_bundled_profile(locale: str = "en") -> Iterator[tuple[BotProfile, Path | None]]:
    """Yield the bundled BotProfile and a filesystem path to its avatar via importlib.resources."""
    pkg = files("agy_tg.resources")
    fname = "bot_profile.ru.toml" if locale.lower().startswith("ru") else "bot_profile.toml"
    prof_ref = pkg.joinpath(fname)
    if not prof_ref.is_file():
        prof_ref = pkg.joinpath("bot_profile.toml")
    with as_file(prof_ref) as prof_path:
        profile = load_bot_profile(prof_path)
        if not profile.avatar:
            yield profile, None
            return
        avatar_name = Path(profile.avatar).name
        avatar_ref = pkg.joinpath(avatar_name)
        if not avatar_ref.is_file():
            yield profile, None
            return
        with as_file(avatar_ref) as avatar_path:
            yield profile, avatar_path
