"""Hermetic tests for photo EXIF/resize/HEIC normalization, originals, and album merging."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image
from pydantic import SecretStr

from agy_tg.attachments import send_photo_bytes_batch
from agy_tg.auth import ActorInfo
from agy_tg.config import Settings
from agy_tg.image_norm import (
    VISION_MAX_SIDE,
    is_supported_image,
    normalize_for_vision,
    prepare_telegram_photo_preview,
)
from agy_tg.media_group import MediaGroupBuffer
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.turn_runner import build_prompt_blocks


def _make_jpeg(
    size: tuple[int, int], *, orientation: int = 1, color: tuple[int, int, int] = (20, 80, 160)
) -> bytes:
    img = Image.new("RGB", size, color)
    exif = img.getexif()
    if orientation != 1:
        exif[274] = orientation
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90, exif=exif)
    return buf.getvalue()


def _make_png(size: tuple[int, int]) -> bytes:
    img = Image.new("RGBA", size, (15, 25, 40, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_heif(size: tuple[int, int]) -> bytes:
    img = Image.new("RGB", size, (40, 120, 60))
    buf = io.BytesIO()
    img.save(buf, format="HEIF")
    return buf.getvalue()


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        bot_token=SecretStr("123:test"),
        owner_id=42,
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
    )


def test_normalize_for_vision_rotates_exif_phone_photo() -> None:
    raw = _make_jpeg((400, 200), orientation=6)
    norm_bytes, norm_mime = normalize_for_vision(raw, mime="image/jpeg")
    assert norm_mime == "image/jpeg"
    with Image.open(io.BytesIO(norm_bytes)) as img:
        # Orientation 6 rotates 90 deg CW: 400x200 becomes 200x400 portrait
        assert img.size == (200, 400)
        assert int(img.getexif().get(274, 1) or 1) == 1


def test_normalize_for_vision_downscales_4k_png_and_keeps_crisp_png() -> None:
    raw = _make_png((3840, 2160))
    norm_bytes, norm_mime = normalize_for_vision(raw, mime="image/png")
    assert norm_mime == "image/png"
    with Image.open(io.BytesIO(norm_bytes)) as img:
        assert max(img.size) == VISION_MAX_SIDE
        assert img.size == (2048, 1152)


def test_normalize_for_vision_preserves_telegram_photo_without_recompressing() -> None:
    raw = _make_jpeg((1280, 720))
    norm_bytes, norm_mime = normalize_for_vision(raw, mime="image/jpeg", from_telegram_photo=True)
    assert norm_mime == "image/jpeg"
    assert norm_bytes == raw


def test_normalize_for_vision_decodes_heic_iphone_photo() -> None:
    assert is_supported_image("image/heic", "IMG_001.HEIC")
    raw = _make_heif((800, 600))
    norm_bytes, norm_mime = normalize_for_vision(raw, mime="image/heic")
    assert norm_mime == "image/jpeg"
    with Image.open(io.BytesIO(norm_bytes)) as img:
        assert img.size == (800, 600)


def test_prepare_telegram_photo_preview_scales_oversized_and_rejects_strip() -> None:
    wide = _make_png((6000, 5000))
    preview = prepare_telegram_photo_preview(wide, "render.png")
    assert preview is not None
    out_name, out_bytes = preview
    assert out_name == "render.jpg"
    with Image.open(io.BytesIO(out_bytes)) as img:
        assert sum(img.size) <= 9600

    strip = _make_png((200, 5000))
    assert prepare_telegram_photo_preview(strip, "tall_strip.png") is None


@pytest.mark.asyncio
async def test_send_photo_bytes_batch_falls_back_to_document_for_tall_strip(
    tmp_path: Path,
) -> None:
    cfg = _settings(tmp_path)
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    strip = _make_png((200, 5000))
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http,
        TelegramClient(cfg.bot_token, http_client=http) as tg,
    ):
        sent = await send_photo_bytes_batch(tg, 42, [("strip.png", strip)])

    assert sent == 1
    assert methods == ["sendDocument"]


@pytest.mark.asyncio
async def test_build_prompt_blocks_saves_originals_and_normalizes_album(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _settings(tmp_path)
    p1 = _make_jpeg((1000, 800))
    p2 = _make_jpeg((600, 400))
    doc_heic = _make_heif((1200, 900))
    payloads = {"f1": p1, "f2": p2, "f3": doc_heic}

    async def _fake_dl(
        _client: TelegramClient,
        _token: str,
        file_id: str,
        *,
        proxy: str | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        _ = (proxy, max_bytes)
        return payloads[file_id]

    monkeypatch.setattr("agy_tg.turn_runner.download_telegram_file_bytes", _fake_dl)
    monkeypatch.setattr("agy_tg.turn_delivery.download_telegram_file_bytes", _fake_dl)

    upload_dir = tmp_path / "uploads"
    async with (
        httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(200, json={"ok": True, "result": {}})
            )
        ) as http,
        TelegramClient(cfg.bot_token, http_client=http) as tg,
    ):
        blocks = await build_prompt_blocks(
            client=tg,
            settings=cfg,
            text="Edit these photos",
            photos=[{"file_id": "f1", "file_unique_id": "u1"}],
            extra_photos=[{"file_id": "f2", "file_unique_id": "u2"}],
            document={
                "file_id": "f3",
                "file_size": len(doc_heic),
                "file_name": "screen.HEIC",
                "mime_type": "image/heic",
            },
            upload_dir=upload_dir,
            locale="en",
        )

    img_blocks = [b for b in blocks if b["type"] == "image"]
    txt_blocks = [b["text"] for b in blocks if b["type"] == "text"]
    assert len(img_blocks) == 3
    assert all(b["mimeType"] == "image/jpeg" for b in img_blocks)
    assert (upload_dir / "photo_u1.jpg").read_bytes() == p1
    assert (upload_dir / "photo_u2.jpg").read_bytes() == p2
    assert (upload_dir / "screen.HEIC").read_bytes() == doc_heic
    assert any("photo_u1.jpg" in t_item for t_item in txt_blocks)
    assert any("screen.HEIC" in t_item for t_item in txt_blocks)


@pytest.mark.asyncio
async def test_media_group_buffer_coalesces_album_into_single_dispatch() -> None:
    flushed: list[tuple[str, list[Any], list[dict[str, Any]]]] = []

    async def _on_flush(
        _actor: ActorInfo,
        text: str,
        first_photo: list[Any],
        _first_doc: dict[str, Any] | None,
        extra_photos: list[dict[str, Any]],
        _extra_docs: list[dict[str, Any]],
    ) -> None:
        flushed.append((text, first_photo, extra_photos))

    buf = MediaGroupBuffer(_on_flush, debounce_sec=0.05)
    actor = ActorInfo(
        user_id=42, chat_id=42, thread_id=0, chat_type="private", username="u", display_name="U"
    )
    buf.add(
        actor=actor,
        media_group_id="mg-1",
        text="Compare these two",
        photos=[{"file_id": "small1"}, {"file_id": "big1"}],
        document=None,
    )
    buf.add(
        actor=actor,
        media_group_id="mg-1",
        text="",
        photos=[{"file_id": "small2"}, {"file_id": "big2"}],
        document=None,
    )
    await asyncio.sleep(0.12)
    await buf.close()

    assert len(flushed) == 1
    caption, first_p, extra_p = flushed[0]
    assert caption == "Compare these two"
    assert first_p == [{"file_id": "big1"}]
    assert extra_p == [{"file_id": "big2"}]
