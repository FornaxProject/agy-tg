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


@pytest.mark.asyncio
async def test_deliver_turn_files_skips_repo_sources_and_configs_in_project_mode(
    tmp_path: Path,
) -> None:
    cfg = _make_settings(tmp_path)
    repo = cfg.projects_root / "work" / "app"
    (repo / "src").mkdir(parents=True)
    (repo / "docs").mkdir(parents=True)
    (repo / ".gitea" / "workflows").mkdir(parents=True)
    sdir = cfg.brain_root / "sid-proj"
    sdir.mkdir(parents=True)
    cfg.scratch_dir.mkdir(parents=True)

    tsx = repo / "src" / "App.tsx"
    html_file = repo / "index.html"
    py_file = repo / "src" / "main.py"
    state_md = repo / "docs" / "session_state.md"
    agents_md = repo / "AGENTS.md"
    ci_yml = repo / ".gitea" / "workflows" / "ci.yml"
    taskfile = repo / "Taskfile.yml"
    pdf_out = repo / "report.pdf"
    plan_md = sdir / "plan.md"

    for f, content in (
        (tsx, "export const App = () => null;"),
        (html_file, "<html></html>"),
        (py_file, "print('hi')"),
        (state_md, "# Session State"),
        (agents_md, "# AGENTS"),
        (ci_yml, "name: ci"),
        (taskfile, "version: '3'"),
        (pdf_out, "%PDF-1.4"),
        (plan_md, "# Plan"),
    ):
        f.write_text(content, encoding="utf-8")

    uploaded_docs: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "sendDocument":
            uploaded_docs.append(request.content.decode("utf-8", errors="ignore"))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    rec = SessionRecord(
        chat_id=42,
        thread_id=0,
        session_id="sid-proj",
        cwd=str(repo),
        extra_dirs=(),
        model="gemini-4-neon",
        effort="high",
        title="work/app",
        updated_at="2026-12-14T12:00:00+00:00",
        mode="project",
    )
    final_md = (
        f"Editing [App.tsx](file://{tsx}), [index.html](file://{html_file}), "
        f"[main.py](file://{py_file}#L1-L5), [session_state.md](file://{state_md}), "
        f"[AGENTS.md](file://{agents_md}), `{ci_yml}`, `{taskfile}`.\n"
        f"Deliverables: [report.pdf](file://{pdf_out}) and [plan.md](file://{plan_md})."
    )
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http,
        TelegramClient(cfg.bot_token, http_client=http) as tg,
    ):
        imgs, docs, arts = await deliver_turn_files(
            tg=tg,
            settings=cfg,
            chat_id=42,
            thread_id=0,
            rec=rec,
            final_text=final_md,
            created_artifacts={plan_md.resolve(): (True, True, "Release plan")},
            on_register_originals=None,
        )

    assert (imgs, docs, arts) == (0, 1, 1)
    assert len(uploaded_docs) == 1
    assert "report.pdf" in uploaded_docs[0]
    for blocked in ("App.tsx", "index.html", "main.py", "session_state.md", "AGENTS.md", "ci.yml"):
        assert blocked not in uploaded_docs[0]


@pytest.mark.asyncio
async def test_deliver_turn_files_allows_generated_csv_in_chat_mode(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    cfg.scratch_dir.mkdir(parents=True)
    csv_file = cfg.scratch_dir / "summary.csv"
    csv_file.write_text("a,b\n1,2\n", encoding="utf-8")

    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http,
        TelegramClient(cfg.bot_token, http_client=http) as tg,
    ):
        imgs, docs, arts = await deliver_turn_files(
            tg=tg,
            settings=cfg,
            chat_id=42,
            thread_id=0,
            rec=_make_record(cfg.scratch_dir),
            final_text=f"Here is your CSV: [summary.csv](file://{csv_file})",
            created_artifacts={},
            on_register_originals=None,
        )

    assert (imgs, docs, arts) == (0, 1, 0)
    assert "sendDocument" in methods


@pytest.mark.asyncio
async def test_deliver_turn_files_skips_non_attachable_refs_without_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_settings(tmp_path)
    repo = tmp_path / "projects" / "app"
    repo.mkdir(parents=True)
    rec = SessionRecord(
        chat_id=42,
        thread_id=0,
        session_id="sid-proj",
        cwd=str(repo),
        extra_dirs=(),
        model="gemini-4-neon",
        effort="high",
        title="app",
        updated_at="2026-12-20T00:00:00+00:00",
        mode="project",
    )
    warnings: list[str] = []
    import agy_tg.turn_delivery as td

    monkeypatch.setattr(td.log, "warning", lambda event, **kw: warnings.append(str(event)))

    async with (
        httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
            )
        ) as http,
        TelegramClient(cfg.bot_token, http_client=http) as tg,
    ):
        imgs, docs, arts = await deliver_turn_files(
            tg=tg,
            settings=cfg,
            chat_id=42,
            thread_id=0,
            rec=rec,
            final_text="See `/other/homelab/docs/hosts.md` and `/other/inventory/services.yaml`.",
            created_artifacts={},
            on_register_originals=None,
        )

    assert (imgs, docs, arts) == (0, 0, 0)
    assert "attachment_blocked_or_missing" not in warnings
