"""Guardrails: PII detection and advice/opinion detection.

Both run *before* retrieval so nothing sensitive is embedded, stored or logged.
"""
from __future__ import annotations

import re

# ------------------------------------------------------------------ PII
_PII_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("email", re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")),
    ("pan", re.compile(r"(?<![A-Za-z0-9])[A-Z]{5}[0-9]{4}[A-Z](?![A-Za-z0-9])", re.I)),
    (
        "otp",
        re.compile(
            r"(?:\b(?:otp|o\.t\.p|one[\s-]?time\s+password|verification\s+code)\b[^\d]{0,20}\d{4,8}\b)"
            r"|(?:\b\d{4,8}\b[^\d]{0,20}\b(?:otp|verification\s+code)\b)",
            re.I,
        ),
    ),
    ("aadhaar", re.compile(r"(?<!\d)\d{4}[\s\-]?\d{4}[\s\-]?\d{4}(?!\d)")),
    (
        "phone",
        re.compile(r"(?<![\d])(?:\+?91[\s\-]?)?[6-9]\d{9}(?![\d])"),
    ),
    (
        "account",
        re.compile(
            r"(?:\b(?:account|a/c|acct|folio)\b[^\d]{0,20}\d{9,18}\b)"
            r"|(?:\b\d{9,18}\b[^\d]{0,20}\b(?:account|folio)\b)",
            re.I,
        ),
    ),
]


def detect_pii(text: str) -> list[str]:
    """Return the list of PII types found. Empty list means clean."""
    found: list[str] = []
    for kind, pattern in _PII_PATTERNS:
        if pattern.search(text):
            found.append(kind)
    return found


# ------------------------------------------------------------------ advice
# High-precision phrases. Deliberately tuned to avoid firing on factual questions
# like "what is the exit load" or "how do I download a statement".
_ADVICE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("recommendation", re.compile(r"\bshould\s+(?:i|we|you)\b", re.I)),
    ("recommendation", re.compile(r"\b(?:buy|sell|hold|switch|redeem)\s+or\s+(?:sell|hold|buy)\b", re.I)),
    ("recommendation", re.compile(r"\bworth\s+(?:it|investing|buying)\b", re.I)),
    ("evaluation", re.compile(r"\b(?:is|are)\s+(?:it|this|that|they|these)\s+(?:a\s+)?(?:good|safe|better|best|bad|risky)\b", re.I)),
    ("evaluation", re.compile(r"\b(?:good|safe|great|smart)\s+(?:investment|bet|option|choice|fund)\b", re.I)),
    ("ranking", re.compile(r"\b(?:best|better|top|worst)\s+(?:fund|scheme|option|investment|mutual fund)\b", re.I)),
    ("ranking", re.compile(r"\bwhich\s+(?:fund|scheme|one|mutual fund)\b.*\b(?:best|better|choose|pick|invest|buy|go for)\b", re.I)),
    ("recommendation", re.compile(r"\b(?:recommend|suggest|advice|advise|suitab(?:le|ility))\b", re.I)),
    ("prediction", re.compile(r"\bwill\s+(?:it|this|that|the\s+fund|my\s+fund)\b.*\b(?:go\s+up|rise|fall|double|give|beat|outperform|grow)\b", re.I)),
    ("prediction", re.compile(r"\b(?:guarantee|sure\s+shot|assured\s+returns?)\b", re.I)),
    ("portfolio", re.compile(r"\b(?:my|our)\s+(?:portfolio|money|savings|investment)\b", re.I)),
    ("portfolio", re.compile(r"\bfor\s+me\b", re.I)),
    ("comparison", re.compile(r"\bcompare\b.*\b(?:returns?|performance|cagr|xirr)\b", re.I)),
    ("comparison", re.compile(r"\b(?:better|higher|lower)\s+returns?\b", re.I)),
    ("timing", re.compile(r"\b(?:good|right|best)\s+time\s+to\s+(?:invest|buy|sell|enter|exit)\b", re.I)),
    ("safety", re.compile(r"\b(?:safe|safer|safest)\s+than\b", re.I)),
]

_PERFORMANCE_PATTERNS = [
    re.compile(r"\b(?:returns?|cagr|xirr|profit|gain(?:s)?|performance)\b", re.I),
    re.compile(r"\bhow\s+much\s+(?:would|will|has|did)\b", re.I),
    re.compile(r"\b\d+\s*(?:%|percent)\s*(?:returns?|cagr)\b", re.I),
]


def detect_advice(text: str) -> str | None:
    """Return the advice category if the query asks for an opinion, else None."""
    for category, pattern in _ADVICE_PATTERNS:
        if pattern.search(text):
            return category
    return None


def asks_for_performance(text: str) -> bool:
    """True when the user is asking about returns/performance rather than scheme facts."""
    hits = sum(1 for p in _PERFORMANCE_PATTERNS if p.search(text))
    # "expense ratio" and "exit load" questions must not trip this.
    if re.search(
        r"\b(?:expense|exit\s+load|benchmark|lock[\s-]?in|riskometer|minimum\s+sip|"
        r"statement|capital\s+gains?|download|tax\s+statement)\b",
        text,
        re.I,
    ):
        hits -= 1
    return hits > 0
