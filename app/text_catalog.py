"""Runtime adapter for the editable bot text catalog in app/texts.json.

All user-visible text fields and keyboard labels are rewritten at the Telegram
API boundary, so handlers do not need to import the catalog individually.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from aiogram import Bot
from aiogram.client.session.middlewares.manager import NextRequestMiddlewareType
from aiogram.methods import TelegramMethod

logger = logging.getLogger(__name__)
CATALOG_PATH = Path(__file__).with_name("texts.json")

_TEXT_FIELDS = {
    "text",
    "caption",
    "title",
    "description",
    "question",
    "explanation",
    "error_message",
    "input_field_placeholder",
    "label",
}


def _build_pattern(replacements: dict[str, str]) -> re.Pattern[str] | None:
    originals = [key for key in replacements if key]
    if not originals:
        return None

    alternatives = []
    for original in sorted(originals, key=len, reverse=True):
        escaped = re.escape(original)
        # A single word should never match inside another word (e.g. «Да» in
        # «Далее»). Phrases and fragments may be replaced within a full message.
        if original.isalpha() or original.isdigit():
            escaped = rf"(?<!\w){escaped}(?!\w)"
        alternatives.append(escaped)

    try:
        return re.compile("|".join(alternatives), flags=re.UNICODE)
    except re.error:
        logger.exception("Could not compile bot text catalog")
        return None


def _load_replacements() -> tuple[dict[str, str], re.Pattern[str] | None]:
    try:
        payload = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        logger.error("Bot text catalog is missing: %s", CATALOG_PATH)
        return {}, None
    except (OSError, json.JSONDecodeError):
        logger.exception("Could not read bot text catalog: %s", CATALOG_PATH)
        return {}, None

    raw_entries = payload.get("texts") if isinstance(payload, dict) else None
    if not isinstance(raw_entries, list):
        logger.error("Bot text catalog must contain a 'texts' array")
        return {}, None

    replacements: dict[str, str] = {}
    for index, entry in enumerate(raw_entries):
        if not isinstance(entry, dict):
            logger.error("Ignoring invalid text catalog entry at index %s", index)
            continue
        original = entry.get("original")
        replacement = entry.get("text")
        if not isinstance(original, str) or not original:
            logger.error("Ignoring text catalog entry %s without a valid 'original'", index)
            continue
        if not isinstance(replacement, str):
            logger.error("Ignoring text catalog entry %s without a valid 'text'", index)
            continue
        if original in replacements and replacements[original] != replacement:
            logger.error("Duplicate text catalog source at index %s: %r", index, original)
            continue
        replacements[original] = replacement

    return replacements, _build_pattern(replacements)


def _file_signature() -> tuple[int, int] | None:
    try:
        stat = CATALOG_PATH.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


_REPLACEMENTS, _REPLACEMENT_PATTERN = _load_replacements()
_CATALOG_SIGNATURE = _file_signature()


def _refresh_catalog() -> None:
    """Reload texts.json when it changes on disk (the project folder is mounted)."""
    global _REPLACEMENTS, _REPLACEMENT_PATTERN, _CATALOG_SIGNATURE
    signature = _file_signature()
    if signature == _CATALOG_SIGNATURE:
        return
    _REPLACEMENTS, _REPLACEMENT_PATTERN = _load_replacements()
    _CATALOG_SIGNATURE = signature


def render_text(value: Any) -> Any:
    """Replace original text fragments with editable values from texts.json."""
    if not isinstance(value, str) or _REPLACEMENT_PATTERN is None:
        return value
    return _REPLACEMENT_PATTERN.sub(
        lambda match: _REPLACEMENTS[match.group(0)],
        value,
    )


def _rewrite_nested(value: Any, seen: set[int]) -> tuple[Any, bool]:
    """Rewrite text inside Telegram models, keyboards, media and poll options."""
    if value is None or id(value) in seen:
        return value, False

    if isinstance(value, str):
        rewritten = render_text(value)
        return rewritten, rewritten != value

    if isinstance(value, list):
        seen.add(id(value))
        changed = False
        for index, item in enumerate(value):
            rewritten, item_changed = _rewrite_nested(item, seen)
            if item_changed:
                value[index] = rewritten
                changed = True
        return value, changed

    if isinstance(value, tuple):
        seen.add(id(value))
        rewritten_items = []
        changed = False
        for item in value:
            rewritten, item_changed = _rewrite_nested(item, seen)
            rewritten_items.append(rewritten)
            changed = changed or item_changed
        return (tuple(rewritten_items) if changed else value), changed

    model_fields = getattr(type(value), "model_fields", None)
    if not isinstance(model_fields, dict):
        return value, False

    seen.add(id(value))
    changed = False
    for field_name in model_fields:
        try:
            current = getattr(value, field_name)
        except (AttributeError, TypeError):
            continue

        if field_name in _TEXT_FIELDS and isinstance(current, str):
            rewritten = render_text(current)
            if rewritten != current:
                setattr(value, field_name, rewritten)
                changed = True
        elif isinstance(current, (list, tuple)) or getattr(
            type(current), "model_fields", None
        ):
            rewritten, field_changed = _rewrite_nested(current, seen)
            if field_changed:
                setattr(value, field_name, rewritten)
                changed = True
    return value, changed


def apply_text_catalog(method: TelegramMethod[Any]) -> bool:
    """Apply the catalog to a Telegram API request and its nested UI objects."""
    _refresh_catalog()
    _updated, changed = _rewrite_nested(method, set())
    return changed


async def text_catalog_middleware(
    make_request: NextRequestMiddlewareType[Any],
    bot: Bot,
    method: TelegramMethod[Any],
) -> Any:
    apply_text_catalog(method)
    return await make_request(bot, method)
