"""Zero-dependency TOML-backed i18n helper (en/ru) with strict fallback and parity inspection."""

from __future__ import annotations

import string
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Any

SUPPORTED_LOCALES: tuple[str, ...] = ("en", "ru")
_LOCALES_DIR = Path(__file__).resolve().parent / "locales"
_FORMATTER = string.Formatter()


def normalize_locale(raw: str | None, *, default: str = "en") -> str:
    """Normalize a locale tag (e.g. 'ru-RU', 'en_US') to a supported locale code."""
    fallback = default if default in SUPPORTED_LOCALES else "en"
    if not raw:
        return fallback
    code = raw.strip().lower().replace("_", "-").split("-", 1)[0]
    return code if code in SUPPORTED_LOCALES else fallback


def _flatten(data: dict[str, Any], prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for key, val in data.items():
        full = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(val, dict):
            out.update(_flatten(val, full))
        else:
            out[full] = str(val)
    return out


@lru_cache(maxsize=8)
def load_catalog(locale: str) -> dict[str, str]:
    """Load and flatten a locale TOML file from src/agy_tg/locales/."""
    code = normalize_locale(locale)
    path = _LOCALES_DIR / f"{code}.toml"
    if not path.is_file():
        return {}
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    return _flatten(raw)


def t(key: str, *, locale: str = "en", **kwargs: object) -> str:
    """Translate a dotted message key with English fallback and format placeholders."""
    code = normalize_locale(locale)
    catalog = load_catalog(code)
    template = catalog.get(key)
    if template is None and code != "en":
        template = load_catalog("en").get(key)
    if template is None:
        return key
    return template.format(**kwargs) if kwargs else template


def list_locale_keys(locale: str) -> set[str]:
    """Return all dotted keys defined in the given locale catalog."""
    return set(load_catalog(locale).keys())


def extract_placeholders(template: str) -> set[str]:
    """Extract named `{placeholder}` identifiers from a translation template."""
    return {
        field_name.split("!", 1)[0].split(":", 1)[0]
        for _lit, field_name, _spec, _conv in _FORMATTER.parse(template)
        if field_name is not None
    }
