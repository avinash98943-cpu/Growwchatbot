"""Shared text utilities used by every pipeline stage."""
from __future__ import annotations

import re
import unicodedata

_INLINE_TAGS = {
    "span", "b", "strong", "i", "em", "a", "sup", "sub", "br", "small", "mark", "u", "abbr",
}

_SENTENCE_SPLIT = re.compile(r'(?<=[.!?])\s+(?=[A-Z\u20b9"(\u201c])')

_WS = re.compile(r"[ \t\u00a0\u200b]+")


def clean_text(value: str) -> str:
    """Normalise whitespace and unicode without destroying currency symbols."""
    if not value:
        return ""
    value = unicodedata.normalize("NFKC", value)
    value = value.replace("\u200b", "").replace("\ufeff", "")
    value = _WS.sub(" ", value)
    return value.strip()


def sentences(text: str) -> list[str]:
    """Split into sentences, keeping decimals and currency amounts intact."""
    text = clean_text(text)
    if not text:
        return []
    parts = [p.strip() for p in _SENTENCE_SPLIT.split(text) if p.strip()]
    return parts or [text]


def token_len(text: str) -> int:
    """Cheap token estimate (good enough for chunk sizing)."""
    return len(re.findall(r"\S+", text))


def slugify(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return value or "section"


def looks_like_value(line: str) -> bool:
    """A short line carrying a number/amount, used to pair with a label."""
    if not line or len(line) > 60:
        return False
    return bool(re.search(r"[\d\u20b9%]", line))


def normalise_amount(value: str) -> str:
    return clean_text(value).replace("Rs ", "\u20b9").replace("Rs. ", "\u20b9")
