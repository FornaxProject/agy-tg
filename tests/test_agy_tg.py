"""Unit tests for quota parsing, SQLite store, HTML rendering, and bot-identity profile."""

from __future__ import annotations

from pathlib import Path

from agy_tg.commands import guest_commands
from agy_tg.quota import format_quota_html, parse_usage_tsv
from agy_tg.render import md_to_tg_html, stop_keyboard
from agy_tg.resources import open_bundled_profile
from agy_tg.store import SessionStore


def test_parse_usage_tsv_and_render() -> None:
    raw = (
        "Gemini Models\tWeekly Limit Remaining\t77%\t2026-12-06T19:16:13Z\n"
        "Gemini Models\tFive Hour Limit Remaining\t9%\t2026-11-30T00:16:13Z\n"
        "Claude and GPT models\tWeekly Limit Remaining\t100%\t1970-01-01T00:00:00Z\n"
    )
    rows = parse_usage_tsv(raw)
    assert len(rows) == 3
    assert rows[1].remaining_pct == 9
    assert rows[1].format_reset_msk() == "30.11 03:16"
    assert rows[2].format_reset_msk() == "—"
    html = format_quota_html(rows)
    assert "🔴" in html
    assert "🟢" in html


def test_session_store_roundtrip(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "state.db")
    try:
        rec = store.upsert(
            chat_id=-100123,
            thread_id=42,
            session_id="sid-1",
            cwd="/workspace/projects/apps/demo-app",
            extra_dirs=("/workspace/projects/libs/tg-kit",),
            model="claude-sonnet-5-5",
            effort="high",
            title="demo-app",
        )
        assert rec.session_id == "sid-1"
        loaded = store.get(-100123, 42)
        assert loaded is not None
        assert loaded.extra_dirs == ("/workspace/projects/libs/tg-kit",)
        assert len(store.list_recent()) == 1
        store.delete(-100123, 42)
        assert store.get(-100123, 42) is None
    finally:
        store.close()


def test_md_to_tg_html_and_danger_stop_button() -> None:
    md = "## Plan\nUse **bold** with `<tag>` and:\n```bash\necho a < b && true\n```\n"
    out = md_to_tg_html(md)
    assert "<b>Plan</b>" in out
    assert "<b>bold</b>" in out
    assert "<code>&lt;tag&gt;</code>" in out
    assert "<pre><code>echo a &lt; b &amp;&amp; true</code></pre>" in out
    kb = stop_keyboard("x:1:0")
    assert kb["inline_keyboard"][0][0]["style"] == "danger"


def test_bot_identity_profile_valid() -> None:
    with open_bundled_profile("en") as (profile, avatar_path):
        assert profile.commands == ()
        assert guest_commands("en")[0]["command"] == "start"
        assert avatar_path is not None and avatar_path.is_file()
    with open_bundled_profile("ru") as (profile_ru, avatar_ru):
        assert profile_ru.commands == ()
        assert guest_commands("ru")[0]["command"] == "start"
        assert avatar_ru is not None and avatar_ru.is_file()
