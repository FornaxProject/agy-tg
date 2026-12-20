"""Inbound vision normalization (EXIF, resize, HEIC) and outbound Telegram photo previews."""

from __future__ import annotations

import io
from pathlib import Path

import pillow_heif
from PIL import Image, ImageOps, UnidentifiedImageError

pillow_heif.register_heif_opener()
Image.MAX_IMAGE_PIXELS = 40_000_000

VISION_MAX_SIDE = 2048
VISION_PNG_MAX_BYTES = 1_500_000
VISION_TARGET_MAX_BYTES = 2_000_000
VISION_HARD_MAX_BYTES = 4_000_000

TG_PHOTO_MAX_BYTES = 10 * 1024 * 1024
TG_PHOTO_SAFE_BYTES = 9_500_000
TG_PHOTO_MAX_SUM_DIM = 10_000
TG_PHOTO_SAFE_SUM_DIM = 9_600
TG_PHOTO_MAX_RATIO = 20.0

INBOUND_IMAGE_MIMES: frozenset[str] = frozenset(
    {
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/heic",
        "image/heif",
        "image/bmp",
        "image/tiff",
    }
)
INBOUND_IMAGE_EXTS: frozenset[str] = frozenset(
    {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".bmp", ".tiff", ".tif"}
)
_LOSSLESS_FORMATS: frozenset[str] = frozenset({"PNG", "WEBP", "BMP", "TIFF"})
_TG_NATIVE_FORMATS: frozenset[str] = frozenset({"JPEG", "PNG", "WEBP"})
_EXIF_ORIENTATION_TAG = 274


def is_supported_image(mime: str, filename: str = "") -> bool:
    """Return True when MIME type or file extension identifies a normalizable image."""
    if mime.lower().strip() in INBOUND_IMAGE_MIMES:
        return True
    return Path(filename).suffix.lower() in INBOUND_IMAGE_EXTS


def _to_rgb(img: Image.Image) -> Image.Image:
    """Flatten alpha channels onto white background and convert to RGB for JPEG output."""
    if img.mode == "RGB":
        return img
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return img.convert("RGB")


def _encode_jpeg_bounded(img: Image.Image, *, target_bytes: int, hard_bytes: int) -> bytes:
    """Encode image as crisp JPEG (4:4:4 first for text clarity), stepping down if oversized."""
    rgb = _to_rgb(img)
    last_out = b""
    for quality, subsampling in ((88, 0), (82, 0), (75, 2), (68, 2)):
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=quality, subsampling=subsampling, optimize=True)
        last_out = buf.getvalue()
        if len(last_out) <= target_bytes:
            return last_out
    if len(last_out) <= hard_bytes:
        return last_out
    # Final size-constrained resize if still above hard_bytes
    w, h = rgb.size
    shrunk = rgb.resize((max(1, w // 2), max(1, h // 2)), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    shrunk.save(buf, format="JPEG", quality=72, optimize=True)
    return buf.getvalue()


def normalize_for_vision(
    raw: bytes,
    *,
    mime: str = "image/jpeg",
    from_telegram_photo: bool = False,
) -> tuple[bytes, str]:
    """Normalize an inbound user image for Vision LLM consumption without blurring screen text.

    Applies EXIF orientation, caps the long edge at 2048px, preserves crisp PNG screenshots
    up to 1.5 MB, and encodes larger photos/HEIC as 4:4:4 JPEG (quality=88).
    """
    try:
        with Image.open(io.BytesIO(raw)) as opened:
            orientation = int(opened.getexif().get(_EXIF_ORIENTATION_TAG, 1) or 1)
            src_fmt = (opened.format or "").upper()
            transposed = ImageOps.exif_transpose(opened)
            img = transposed.copy()
    except Image.DecompressionBombError as exc:
        raise ValueError("Image exceeds safety pixel limit") from exc
    except (UnidentifiedImageError, OSError) as exc:
        if from_telegram_photo and 0 < len(raw) <= VISION_HARD_MAX_BYTES:
            return (raw, mime)
        raise ValueError("Unsupported or corrupted image") from exc

    w, h = img.size
    needs_resize = max(w, h) > VISION_MAX_SIDE

    if (
        from_telegram_photo
        and orientation == 1
        and not needs_resize
        and src_fmt == "JPEG"
        and len(raw) <= VISION_TARGET_MAX_BYTES
    ):
        return (raw, "image/jpeg")

    if (
        orientation == 1
        and not needs_resize
        and src_fmt == "PNG"
        and len(raw) <= VISION_PNG_MAX_BYTES
    ):
        return (raw, "image/png")

    if needs_resize:
        img.thumbnail((VISION_MAX_SIDE, VISION_MAX_SIDE), Image.Resampling.LANCZOS)

    if src_fmt in _LOSSLESS_FORMATS:
        png_buf = io.BytesIO()
        img.save(png_buf, format="PNG", optimize=True)
        png_bytes = png_buf.getvalue()
        if len(png_bytes) <= VISION_PNG_MAX_BYTES:
            return (png_bytes, "image/png")

    jpg_bytes = _encode_jpeg_bounded(
        img, target_bytes=VISION_TARGET_MAX_BYTES, hard_bytes=VISION_HARD_MAX_BYTES
    )
    return (jpg_bytes, "image/jpeg")


def prepare_telegram_photo_preview(raw: bytes, filename: str) -> tuple[str, bytes] | None:
    """Prepare an outbound image for Telegram `sendPhoto` (<=10 MB, w+h<=10000, ratio<=20).

    Returns `(preview_name, preview_bytes)` or `None` when the image cannot be sent as a photo
    (e.g., ultra-tall screenshot strip > 20:1) and should be sent as a document instead.
    """
    try:
        with Image.open(io.BytesIO(raw)) as opened:
            src_fmt = (opened.format or "").upper()
            w, h = opened.size
            if w <= 0 or h <= 0:
                return None
            ratio = max(w / h, h / w)
            if ratio > TG_PHOTO_MAX_RATIO:
                return None
            if (
                len(raw) <= TG_PHOTO_MAX_BYTES
                and (w + h) <= TG_PHOTO_MAX_SUM_DIM
                and src_fmt in _TG_NATIVE_FORMATS
            ):
                return (filename, raw)
            img = ImageOps.exif_transpose(opened).copy()
    except Image.DecompressionBombError:
        return None
    except (UnidentifiedImageError, OSError):
        if 0 < len(raw) <= TG_PHOTO_MAX_BYTES:
            return (filename, raw)
        return None

    w, h = img.size
    if w <= 0 or h <= 0 or max(w / h, h / w) > TG_PHOTO_MAX_RATIO:
        return None
    if (w + h) > TG_PHOTO_SAFE_SUM_DIM:
        scale = TG_PHOTO_SAFE_SUM_DIM / float(w + h)
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
    elif len(raw) > TG_PHOTO_MAX_BYTES and max(w, h) > 4096:
        img.thumbnail((4096, 4096), Image.Resampling.LANCZOS)

    out = _encode_jpeg_bounded(img, target_bytes=TG_PHOTO_SAFE_BYTES, hard_bytes=TG_PHOTO_MAX_BYTES)
    if not out or len(out) > TG_PHOTO_MAX_BYTES:
        return None
    return (f"{Path(filename).stem}.jpg", out)
