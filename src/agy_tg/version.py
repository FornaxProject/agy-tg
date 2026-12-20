"""Runtime version resolution, SemVer comparison, and install-mode detection."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Literal

InstallKind = Literal["git_checkout", "package"]

_SEMVER_RE = re.compile(
    r"^v?(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?"
    r"(?:\+(?P<build>[0-9A-Za-z.-]+))?$"
)
_GIT_DESCRIBE_POST_RE = re.compile(r"^v?(?P<ver>\d+\.\d+\.\d+)-(?P<dist>\d+)-g(?P<sha>[0-9a-f]+)$")
_STRICT_TAG_RE = re.compile(r"^v\d+\.\d+\.\d+$")


@dataclass(frozen=True, slots=True)
class SemVer:
    """Parsed semantic version with stable-over-prerelease comparison."""

    major: int
    minor: int
    patch: int
    pre: str = ""

    def sort_key(self) -> tuple[int, int, int, int, str]:
        return (self.major, self.minor, self.patch, 1 if not self.pre else 0, self.pre)

    def __str__(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        return f"{base}-{self.pre}" if self.pre else base


def parse_semver(raw: str) -> SemVer | None:
    """Parse a SemVer string (with optional leading 'v' and '+build' metadata)."""
    text = raw.strip()
    if (m := _SEMVER_RE.match(text)) is None:
        return None
    return SemVer(
        major=int(m.group("major")),
        minor=int(m.group("minor")),
        patch=int(m.group("patch")),
        pre=m.group("pre") or "",
    )


def is_strict_release_tag(tag: str) -> bool:
    """Return True only for canonical stable Git tags like `v1.4.0`."""
    return _STRICT_TAG_RE.match(tag.strip()) is not None


def is_newer_version(candidate: str, current: str) -> bool:
    """Return True when `candidate` is strictly newer than `current`."""
    cand = parse_semver(candidate)
    cur = parse_semver(current)
    if cand is None or cur is None:
        return False
    return cand.sort_key() > cur.sort_key()


def normalize_tag(raw: str) -> str:
    """Format a version string with a single leading 'v' (e.g. '1.3.0' -> 'v1.3.0')."""
    clean = raw.strip()
    if not clean:
        return "v0.0.0"
    return clean if clean.startswith("v") else f"v{clean}"


def detect_repo_root(start: Path | None = None) -> Path | None:
    """Return the source checkout root if running from a git checkout with pyproject.toml."""
    root = start if start is not None else Path(__file__).resolve().parents[2]
    if (root / ".git").exists() and (root / "pyproject.toml").is_file():
        return root
    return None


def detect_install_kind(repo_root: Path | None = None) -> InstallKind:
    """Detect whether agy-tg runs from a git checkout or a packaged wheel install."""
    return "git_checkout" if detect_repo_root(repo_root) is not None else "package"


def git_describe_version(repo_root: Path) -> str | None:
    """Derive a SemVer-compatible version string from `git describe --tags --always`."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "describe", "--tags", "--always"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    raw = proc.stdout.strip()
    if proc.returncode != 0 or not raw:
        return None
    if (post := _GIT_DESCRIBE_POST_RE.match(raw)) is not None:
        return f"{post.group('ver')}+{post.group('dist')}.g{post.group('sha')}"
    if (sv := parse_semver(raw)) is not None:
        return str(sv)
    return f"0.0.0+g{raw}"


def resolve_version(*, package_name: str = "agy-tg", repo_root: Path | None = None) -> str:
    """Resolve runtime version from package metadata with git-describe fallback for checkouts."""
    meta_ver: str | None = None
    try:
        meta_ver = version(package_name)
    except PackageNotFoundError:
        meta_ver = None
    if meta_ver and meta_ver != "0.0.0":
        return meta_ver
    root = detect_repo_root(repo_root)
    if root is not None and (git_ver := git_describe_version(root)) is not None:
        return git_ver
    return meta_ver or "0.0.0"
