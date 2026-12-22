"""Hermetic tests for version resolution, SemVer comparison, and bundled resources."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from agy_tg.resources import open_bundled_profile
from agy_tg.version import (
    detect_install_kind,
    git_describe_version,
    is_newer_version,
    is_strict_release_tag,
    normalize_tag,
    parse_semver,
    resolve_version,
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def test_semver_parse_and_comparison() -> None:
    assert str(parse_semver("v1.3.0")) == "1.3.0"
    assert str(parse_semver("1.4.0+3.gabcdef")) == "1.4.0"
    assert parse_semver("not-a-version") is None

    assert is_newer_version("v1.4.0", "1.3.0")
    assert is_newer_version("1.4.0", "1.4.0-rc1")
    assert not is_newer_version("v1.3.0", "v1.3.0")
    assert not is_newer_version("v1.3.0", "1.3.0+2.g4706d40")
    assert not is_newer_version("v1.2.9", "1.3.0")
    assert not is_newer_version("bad", "1.3.0")
    assert is_strict_release_tag("v1.4.0")
    assert not is_strict_release_tag("v1.4.0-rc1")
    assert not is_strict_release_tag("1.4.0")
    assert normalize_tag("1.3.0") == "v1.3.0"
    assert normalize_tag("v1.3.0") == "v1.3.0"


def test_git_describe_and_resolve_version_in_tmp_repo(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "ci@example.test")
    _git(tmp_path, "config", "user.name", "CI")
    (tmp_path / "a.txt").write_text("v1\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "init")
    _git(tmp_path, "tag", "v1.3.0")

    assert detect_install_kind(tmp_path) == "git_checkout"
    assert git_describe_version(tmp_path) == "1.3.0"
    assert resolve_version(package_name="nonexistent-pkg-xyz", repo_root=tmp_path) == "1.3.0"

    (tmp_path / "a.txt").write_text("v2\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "next")
    post = git_describe_version(tmp_path)
    assert post is not None
    assert post.startswith("1.3.0+1.g")


def test_detect_install_kind_package(tmp_path: Path) -> None:
    assert detect_install_kind(tmp_path) == "package"
    assert resolve_version(package_name="nonexistent-pkg-xyz", repo_root=tmp_path) == "0.0.0"


def test_resolve_version_prefers_non_zero_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("agy_tg.version.version", lambda _name: "2.1.0")
    assert resolve_version(repo_root=tmp_path) == "2.1.0"


def test_bundled_profiles_en_and_ru() -> None:
    with open_bundled_profile("en") as (en_prof, en_avatar):
        assert en_prof.name
        assert en_prof.commands == ()
        assert en_avatar is not None and en_avatar.name == "agy-tg.jpg" and en_avatar.is_file()
    with open_bundled_profile("ru") as (ru_prof, ru_avatar):
        assert ru_prof.name != en_prof.name
        assert ru_prof.commands == ()
        assert ru_avatar is not None and ru_avatar.is_file()
    with open_bundled_profile("de") as (fallback_prof, _):
        assert fallback_prof.name == en_prof.name
