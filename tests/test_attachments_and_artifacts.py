"""Tests for attachment safety, Markdown rendering, artifact browser, and file delivery."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from agy_tg.artifacts import (
    ArtifactInfo,
    discover_artifacts,
    render_artifact_card,
    render_artifacts_screen,
)
from agy_tg.attachments import allowed_roots, extract_file_refs, is_safe_path
from agy_tg.config import Settings
from agy_tg.markdown_html import md_to_tg_html
from agy_tg.store import SessionRecord
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.turn_delivery import deliver_turn_files


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        bot_token=SecretStr("123:test-token"),
        owner_id=42,
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
    )


def _make_record(cwd: Path, sid: str = "sid-1") -> SessionRecord:
    return SessionRecord(
        chat_id=42,
        thread_id=0,
        session_id=sid,
        cwd=str(cwd),
        extra_dirs=(),
        model="gemini-4-neon",
        effort="high",
        title="chat",
        updated_at="2026-12-06T12:00:00+00:00",
        mode="chat",
    )


def test_extract_refs_and_zero_trust_path_guards(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    brain_dir = cfg.brain_root / "sid-1"
    brain_dir.mkdir(parents=True)
    cfg.scratch_dir.mkdir(parents=True)

    scan = brain_dir / "scan.png"
    scan.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    report = brain_dir / "report.pdf"
    report.write_bytes(b"%PDF-1.4\n")
    secret_env = brain_dir / ".env"
    secret_env.write_text("TOKEN=secret", encoding="utf-8")
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"png")
    escape_link = brain_dir / "escape.png"
    escape_link.symlink_to(outside)

    md = (
        f"Готово: [scan.png](file://{scan}) и [report.pdf](file://{report}#page=1)\n"
        f"Также `{scan}` и [bad](file://{secret_env}) и [out](file://{escape_link})"
    )
    refs = extract_file_refs(md)
    assert refs == [scan, report, secret_env, escape_link]

    roots = allowed_roots(cfg, _make_record(cfg.scratch_dir))
    assert is_safe_path(scan, roots) == scan.resolve()
    assert is_safe_path(report, roots) == report.resolve()
    assert is_safe_path(secret_env, roots) is None
    assert is_safe_path(escape_link, roots) is None
    assert is_safe_path(outside, roots) is None


def test_markdown_html_renders_file_links_alerts_and_tables() -> None:
    src = (
        "Скан: [scan.png](file:///home/u/scan.png)\n"
        "![Предпросмотр](/home/u/scan.png)\n\n"
        "> [!NOTE]\n> Проверка алерта\n\n"
        "| Поле | Значение |\n| --- | --- |\n| Размер | 1466x918 |"
    )
    html = md_to_tg_html(src)
    assert "file://" not in html
    assert "📎 <code>scan.png</code>" in html
    assert "🖼 <i>Предпросмотр</i>" in html
    assert "<blockquote>ℹ️ <b>Note</b>\nПроверка алерта</blockquote>" in html
    assert "<blockquote>ℹ️ <b>Примечание</b>\nПроверка алерта</blockquote>" in md_to_tg_html(
        src, locale="ru"
    )
    assert "<pre>" in html and "1466x918" in html


def test_discover_and_render_artifacts(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    sdir = cfg.brain_root / "sid-1"
    sdir.mkdir(parents=True)
    (sdir / "scratch").mkdir()
    (sdir / "scratch" / "debug.png").write_bytes(b"123")
    (sdir / ".hidden").write_text("x", encoding="utf-8")

    md = sdir / "plan.md"
    md.write_text("# Plan\nStep 1", encoding="utf-8")
    (sdir / "plan.md.metadata.json").write_text(
        json.dumps({"summary": "План релиза", "userFacing": True, "requestFeedback": True}),
        encoding="utf-8",
    )
    pdf = sdir / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4")

    items = discover_artifacts(cfg.brain_root, "sid-1")
    names = {item.name for item in items}
    assert names == {"plan.md", "report.pdf"}

    screen_html, kb = render_artifacts_screen(items)
    assert "plan.md" in screen_html and "План релиза" in screen_html
    assert any("👀 Read" in btn["text"] for row in kb["inline_keyboard"] for btn in row)

    plan_item = next(i for i in items if i.name == "plan.md")
    card_html, card_kb = render_artifact_card(plan_item, 0)
    assert "Plan awaiting approval" in card_html
    flat = [btn["text"] for row in card_kb["inline_keyboard"] for btn in row]
    assert "✅ Approve (YES)" in flat and "✏️ Revisions" in flat


@pytest.mark.asyncio
async def test_deliver_turn_files_sends_media_group_pdf_and_md_card(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    sdir = cfg.brain_root / "sid-1"
    sdir.mkdir(parents=True)
    cfg.scratch_dir.mkdir(parents=True)

    p1 = sdir / "scan.png"
    p2 = sdir / "restored.png"
    pdf = sdir / "report.pdf"
    md_art = sdir / "summary.md"
    for f, data in ((p1, b"png1"), (p2, b"png2"), (pdf, b"%PDF"), (md_art, b"# Summary")):
        f.write_bytes(data)

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(calls)}})

    transport = httpx.MockTransport(handler)
    async with (
        httpx.AsyncClient(transport=transport) as http,
        TelegramClient(cfg.bot_token, http_client=http) as tg,
    ):
        final_md = (
            f"[scan.png](file://{p1}) [restored.png](file://{p2}) "
            f"[report.pdf](file://{pdf}) [summary.md](file://{md_art})"
        )
        imgs, docs, arts = await deliver_turn_files(
            tg=tg,
            settings=cfg,
            chat_id=42,
            thread_id=0,
            rec=_make_record(cfg.scratch_dir),
            final_text=final_md,
            created_artifacts={md_art.resolve(): (True, False, "Краткий отчёт")},
            on_register_originals=lambda _paths: "a:orig:1",
        )

    assert (imgs, docs, arts) == (2, 1, 1)
    assert "sendMediaGroup" in calls
    assert "sendDocument" in calls
    assert calls.count("sendMessage") >= 2  # originals button + markdown artifact card
    assert isinstance(ArtifactInfo(path=p1, name="scan.png", size=4), ArtifactInfo)
