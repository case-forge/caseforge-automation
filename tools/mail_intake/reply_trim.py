
from __future__ import annotations

import re

_ON_WROTE = re.compile(
    r"(?:^|(?<=[.!?]\s)|(?<=[.!?]))[ \t]*"
    r"On\s+(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*\b|\d{1,2}\b"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\b)"
    r"(?=(?:.|\n){0,200}?(?:\b(?:19|20)\d{2}\b|\d{1,2}:\d{2}))"
    r"(?:.|\n){0,200}?\bwrote:",
    re.M,
)

_TEXT_MARKERS = (
    re.compile(r"-{2,}\s*(?:original|forwarded)\s+message\s*-{2,}", re.I),
    _ON_WROTE,
    re.compile(r"\bFrom:\s.{1,300}?\b(?:Sent|Date):\s.{1,300}?\bTo:\s", re.I | re.S),
)
_HTML_MARKERS = (
    re.compile(r"<blockquote\b", re.I),
    re.compile(r"""id=["'](?:divRplyFwdMsg|appendonsend)["']""", re.I),
    re.compile(r"border-top\s*:\s*solid\s*#(?:E1E1E1|B5C4DF)", re.I),
)
_QUOTED_LINE_RE = re.compile(r"^[ \t]*>.*(?:\n|$)", re.M)


def _cut_html(text: str) -> str:
    cut = len(text)
    for pattern in _HTML_MARKERS:
        match = pattern.search(text)
        if match:
            cut = min(cut, max(text.rfind("<", 0, match.start() + 1), 0))
    return text[:cut]


def _cut_text(text: str) -> str:
    cut = len(text)
    for pattern in _TEXT_MARKERS:
        match = pattern.search(text)
        if match:
            cut = min(cut, match.start())
    return text[:cut]


def trim_quoted_reply(text: str) -> str:
    original = str(text or "")
    trimmed = _cut_html(original)
    trimmed = _cut_text(trimmed)
    trimmed = _QUOTED_LINE_RE.sub("", trimmed)
    trimmed = trimmed.rstrip(" \t\r\n-_")
    if not re.sub(r"<[^>]*>|&nbsp;|\s", "", trimmed):
        return original
    return trimmed
