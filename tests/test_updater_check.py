"""Hermetic tests for GitHub Release checker (ETag, rate-limit backoff, SemVer filtering)."""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest

from agy_tg.updater_check import ReleaseChecker


def _release_json(
    tag: str = "v1.4.0",
    *,
    draft: bool = False,
    prerelease: bool = False,
    body: str = "Release notes body",
    assets: list[dict[str, str]] | None = None,
) -> dict[str, object]:
    return {
        "tag_name": tag,
        "name": f"agy-tg {tag}",
        "html_url": f"https://github.com/FornaxProject/agy-tg/releases/tag/{tag}",
        "published_at": "2026-12-20T12:00:00Z",
        "draft": draft,
        "prerelease": prerelease,
        "body": body,
        "assets": assets
        if assets is not None
        else [
            {"name": "SHA256SUMS.txt"},
            {"name": "SHA256SUMS.txt.bundle"},
            {"name": "agy_tg-1.4.0-py3-none-any.whl"},
        ],
    }


@pytest.mark.asyncio
async def test_release_check_etag_and_304_cache(tmp_path: Path) -> None:
    calls: list[dict[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(dict(req.headers))
        if req.headers.get("if-none-match") == 'W/"abc"':
            return httpx.Response(304)
        return httpx.Response(
            200,
            headers={"etag": 'W/"abc"'},
            json=_release_json("v1.4.0"),
        )

    state_path = tmp_path / "update_state.json"
    checker = ReleaseChecker(
        repo="FornaxProject/agy-tg",
        state_path=state_path,
        current_version_fn=lambda: "1.3.0",
        transport=httpx.MockTransport(handler),
    )

    first = await checker.check()
    assert first.update_available is True
    assert first.latest is not None
    assert first.latest.tag_name == "v1.4.0"
    assert first.latest.has_verified_assets is True
    assert checker.should_notify(first) is True
    assert (os.stat(state_path).st_mode & 0o777) == 0o600

    checker.mark_notified("v1.4.0")
    assert checker.should_notify(first) is False

    # Reload from disk to verify persistence and ETag 304 flow
    checker2 = ReleaseChecker(
        repo="FornaxProject/agy-tg",
        state_path=state_path,
        current_version_fn=lambda: "1.3.0",
        transport=httpx.MockTransport(handler),
    )
    second = await checker2.check()
    assert second.not_modified is True
    assert second.update_available is True
    assert second.latest is not None and second.latest.tag_name == "v1.4.0"
    assert checker2.should_notify(second) is False
    assert calls[1].get("if-none-match") == 'W/"abc"'


@pytest.mark.asyncio
async def test_release_check_rate_limit_backoff(tmp_path: Path) -> None:
    now = 1_700_000_000.0
    hits = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal hits
        hits += 1
        return httpx.Response(403, headers={"x-ratelimit-reset": str(int(now + 600))})

    checker = ReleaseChecker(
        repo="FornaxProject/agy-tg",
        state_path=tmp_path / "update_state.json",
        current_version_fn=lambda: "1.3.0",
        transport=httpx.MockTransport(handler),
        now_fn=lambda: now,
    )
    res1 = await checker.check()
    assert "403" in res1.error
    assert res1.rate_limited_until == now + 600
    assert hits == 1

    # Subsequent non-forced call respects backoff without hitting the network
    res2 = await checker.check()
    assert res2.error == "rate_limited"
    assert hits == 1


@pytest.mark.asyncio
async def test_release_check_ignores_prerelease_and_invalid_repo(tmp_path: Path) -> None:
    checker_bad = ReleaseChecker(
        repo="bad/repo/extra",
        state_path=tmp_path / "s1.json",
        current_version_fn=lambda: "1.3.0",
    )
    bad = await checker_bad.check()
    assert "invalid" in bad.error

    def pre_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_release_json("v1.5.0-rc1", prerelease=True))

    checker_pre = ReleaseChecker(
        repo="FornaxProject/agy-tg",
        state_path=tmp_path / "s2.json",
        current_version_fn=lambda: "1.3.0",
        transport=httpx.MockTransport(pre_handler),
    )
    res = await checker_pre.check()
    assert res.latest is None
    assert res.update_available is False
