"""Security regression tests for C-01..C-04, H-06, and M-01 audit findings."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import structlog
from pydantic import SecretStr

from agy_tg.artifacts import discover_artifacts
from agy_tg.attachments import is_safe_path, read_file_nofollow
from agy_tg.auth import redact_sensitive_tokens, scrub_sensitive_text
from agy_tg.config import Settings
from agy_tg.permission_guard import GuestPermissionGuard, is_safe_fetch_url
from agy_tg.render import download_telegram_file_bytes
from agy_tg.store import SessionStore
from agy_tg.tg_kit.client import TelegramApiError, TelegramClient
from agy_tg.tg_kit.logging import redact_bot_tokens
from agy_tg.voice import VoiceTranscriber, transcribe_telegram_voice


def test_artifacts_rejects_symlinks_and_traversal(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    sdir = brain / "sid-1"
    sdir.mkdir(parents=True)
    secret = tmp_path / "host_env"
    secret.write_text("AGY_TG_BOT_TOKEN=123456:SECRET\n", encoding="utf-8")
    good = sdir / "report.md"
    good.write_text("# Report\n", encoding="utf-8")
    link = sdir / "loot.md"
    os.symlink(secret, link)

    items = discover_artifacts(brain, "sid-1")
    assert [i.name for i in items] == ["report.md"]
    assert discover_artifacts(brain, "../brain") == []
    assert discover_artifacts(brain, "") == []
    assert is_safe_path(link, (sdir.resolve(),)) is None
    with pytest.raises(OSError):
        read_file_nofollow(link, max_bytes=1024)


@pytest.mark.asyncio
async def test_file_download_error_never_leaks_bot_token_to_guest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "987654321:ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567"

    def _tg_handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "getFile":
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/v1.ogg"}})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    sent_texts: list[str] = []

    class _FailClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def __aenter__(self) -> _FailClient:
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

        async def get(self, url: str) -> httpx.Response:
            req = httpx.Request("GET", url)
            return httpx.Response(502, request=req)

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(_tg_handler)) as http,
        TelegramClient(SecretStr(token), http_client=http) as tg,
    ):
        monkeypatch.setattr("agy_tg.render.httpx.AsyncClient", _FailClient)
        with pytest.raises(TelegramApiError) as exc_info:
            await download_telegram_file_bytes(tg, token, "fid-1")
        assert token not in str(exc_info.value)

        class _Ctrl:
            cfg = Settings(
                bot_token=SecretStr(token),
                owner_id=100,
                projects_root=tmp_path,
                db_path=tmp_path / "state.db",
            )
            voice = VoiceTranscriber(model_factory=lambda _n: cast(Any, object()))

            def __init__(self, client: TelegramClient) -> None:
                self.tg = client

            def locale_for(self, _uid: int | None) -> str:
                return "en"

            def is_guest_user(self, uid: int | None) -> bool:
                return uid == 200

        async def _capture_send(_tg: Any, _cid: int, text: str, **_kw: Any) -> int:
            sent_texts.append(text)
            return 1

        monkeypatch.setattr("agy_tg.voice.send_topic_message", _capture_send)
        res = await transcribe_telegram_voice(
            cast(Any, _Ctrl(tg)),
            {"voice": {"file_id": "fid-1", "file_size": 100}},
            chat_id=200,
            thread_id=0,
            user_id=200,
        )
        assert res is None
        assert all(token not in msg and "HTTP 502" not in msg for msg in sent_texts)


def test_structlog_redacts_tokens_inside_formatted_exc_info() -> None:
    bot_tok = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ987654"
    oauth_enc = "4%2F0AfJohXlSuperSecretCode999999"
    try:
        raise RuntimeError(f"failed https://api.telegram.org/file/bot{bot_tok}/a?code={oauth_enc}")
    except RuntimeError:
        event: dict[str, Any] = {"event": "boom", "exc_info": True}
        event = dict(structlog.processors.format_exc_info(None, "error", event))
        event = dict(redact_bot_tokens(None, "error", event))
        event = dict(redact_sensitive_tokens(None, "error", event))
    rendered = json.dumps(event)
    assert bot_tok not in rendered
    assert oauth_enc not in rendered
    assert "bot<REDACTED>" in rendered
    assert "4%2F0<REDACTED>" in scrub_sensitive_text(oauth_enc)


def test_permission_guard_blocks_ssrf_move_escape_and_case_bypass(tmp_path: Path) -> None:
    guard = GuestPermissionGuard(
        guest_data_root=tmp_path,
        session_owner_lookup=lambda sid: 200 if sid == "s1" else None,
        allow_sandbox_shell=True,
    )
    for bad_url in (
        "http://127.0.0.1:8080/admin",
        "http://[::1]/",
        "http://0x7f000001/",
        "http://2130706433/",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.1/",
        "http://10.0.0.5/",
        "http://service.internal/api",
        "file:///etc/passwd",
    ):
        assert not is_safe_fetch_url(bad_url), bad_url
        assert not guard.evaluate("s1", {"toolCall": {"name": "fetch", "args": {"url": bad_url}}})
    assert is_safe_fetch_url("https://docs.python.org/3/")
    assert guard.evaluate(
        "s1", {"toolCall": {"name": "fetch", "args": {"url": "https://docs.python.org/3/"}}}
    )
    # Move with valid source but out-of-sandbox destination must be denied
    user_dir = tmp_path / "users" / "200"
    user_dir.mkdir(parents=True)
    assert not guard.evaluate(
        "s1",
        {
            "toolCall": {
                "name": "move_file",
                "kind": "move",
                "args": {"source": str(user_dir / "a.txt"), "destination": "/etc/evil"},
            }
        },
    )
    # Case-insensitive BypassSandbox check
    assert not guard.evaluate(
        "s1",
        {
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "python3 -c 'print(1)'", "bypassSandbox": True},
            }
        },
    )
    # Invalid session_id must not expose shared brain root
    assert len(guard._allowed_roots(200, "")) == 1
    assert len(guard._allowed_roots(200, "../escape")) == 1


def test_guest_wrapper_and_installer_hardening_invariants() -> None:
    repo = Path(__file__).resolve().parents[1]
    ctl = (repo / "deploy" / "guest" / "agy-guest-ctl").read_text(encoding="utf-8")
    inst = (repo / "deploy" / "guest" / "install-guest.sh").read_text(encoding="utf-8")
    assert '/usr/local/libexec/agy-guest"' in ctl
    assert "/usr/local/bin/agy" not in ctl
    assert 'sudo -u "$OWNER_USER" -H cat -- "$real_src"' in ctl
    assert "--unshare-pid" in ctl and "--unshare-ipc" in ctl and "--new-session" in ctl
    assert '--ro-bind "$SETTINGS_FILE" "$SETTINGS_FILE"' in ctl
    assert "exit 78" in ctl
    assert 'install -m 0440 -o root -g "$GUEST_USER"' in inst


def test_store_permissions_exact_lookup_and_title_reset(tmp_path: Path) -> None:
    db_path = tmp_path / "secure" / "state.db"
    store = SessionStore(db_path)
    try:
        assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(db_path.parent.stat().st_mode) == 0o700
        store.upsert(
            chat_id=10,
            thread_id=0,
            session_id="session-abcdef",
            cwd="/tmp",
            extra_dirs=(),
            model="m",
            effort="low",
            title="Old Title",
            user_id=200,
        )
        assert store.get_by_session_id("session-abc", exact_only=False) is not None
        assert store.get_by_session_id("session-abc", exact_only=True) is None
        assert store.get_by_session_id("session-abcdef", exact_only=True) is not None
        # Switching to a new session with empty title must not inherit Old Title
        rec2 = store.upsert(
            chat_id=10,
            thread_id=0,
            session_id="session-new",
            cwd="/tmp",
            extra_dirs=(),
            model="m",
            effort="low",
            title="",
            user_id=200,
        )
        assert rec2.title == ""
    finally:
        store.close()
