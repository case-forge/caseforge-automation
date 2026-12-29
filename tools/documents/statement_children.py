from __future__ import annotations

import datetime as dt
import difflib
import re
from collections.abc import Mapping, Sequence
from typing import Any

from london_time import london_today

_WORD = r"[A-Z][\w'’]*(?:-[A-Z][\w'’]*)*"
_NAME = rf"(?P<name>{_WORD}(?:\s+{_WORD}){{1,4}})"
_KNOWN_AS = r"(?:\s*\([^)]{0,40}\)|\s+(?:previously|also|formerly)\s+known\s+as\s+[A-Z][\w'’-]*(?:\s+[A-Z][\w'’-]*)?)?"
_WORDED = r"\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?[A-Za-z]{3,9},?\s+\d{4}"
_NUMERIC = r"\d{1,2}[./]\d{1,2}[./](?:\d{4}|\d{2})(?!\d)"
_BORN_RE = re.compile(
    rf"(?<![\w'’-]){_NAME}{_KNOWN_AS},?\s+(?:(?:who\s+)?(?:was\s+)?born\s+(?:on\s+)?(?:the\s+)?(?P<worded>{_WORDED}|{_NUMERIC})|(?P<bare>{_NUMERIC}))"
)
_NUMBERS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}
_WITH_RESPONDENT_RE = re.compile(
    rf"(?i)\b(?P<n>{'|'.join(_NUMBERS)}|\d)\s+(?:child|children|sons?|daughters?)\s+(?:together\s+)?with\s+the\s+respondent\b"
)
_NEXT_CHILDREN_RE = re.compile(r"(?i)\b(?:I\s+(?:also\s+)?have|my)\s+(?:(?:a|an|one|two|three|four|\d)\s+)?(?:other|older|elder|another|further)\b")
_RESPONDENT_BORN_RE = re.compile(
    rf"\b[Tt]he\s+[Rr]espondent(?:'s|’s)?\s+(?:\([^)]{{0,60}}\)\s+)?(?:was\s+born\s+on|date\s+of\s+birth\s+is|is\s+born\s+on)\s+(?:the\s+)?({_WORDED}|{_NUMERIC})"
)


def flat(text: str) -> str:
    return " ".join(str(text or "").split())


def iso_date(value: str) -> str:
    text = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b|,|\bof\b", " ", flat(value), flags=re.I)
    text = re.sub(r"\s+", " ", text.replace(".", "/")).strip()
    for pattern in ("%d/%m/%Y", "%d/%m/%y", "%d %B %Y", "%d %b %Y"):
        try:
            day = dt.datetime.strptime(text, pattern).date()
        except ValueError:
            continue
        return day.isoformat() if 1900 < day.year and day <= london_today() else ""
    return ""


def _key(name: Any) -> list[str]:
    return re.findall(r"[a-z0-9]+", str(name or "").lower())


def named_with_dates(text: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for found in _BORN_RE.finditer(flat(text)):
        dob = iso_date(found.group("worded") or found.group("bare"))
        if dob:
            out.append((found.group("name"), dob))
    return out


def _same(record: Any, stated: Any) -> bool:
    a, b = set(_key(record)), set(_key(stated))
    return len(a) > 1 and len(b) > 1 and (a <= b or b <= a)


def respondent_dob(text: str) -> str:
    dates = {iso_date(m.group(1)) for m in _RESPONDENT_BORN_RE.finditer(flat(text))} - {""}
    return dates.pop() if len(dates) == 1 else ""


def _misspelt_twin(row: Mapping[str, Any], rows: Sequence[Mapping[str, Any]], words: set[str]) -> bool:
    mine = _key(row.get("child_name"))
    if not mine or mine[0] in words:
        return False
    for other in rows:
        theirs = _key(other.get("child_name"))
        if other is row or not theirs or other.get("dob_iso") != row.get("dob_iso") or theirs[0] not in words:
            continue
        if difflib.SequenceMatcher(None, " ".join(mine), " ".join(theirs)).ratio() >= 0.85:
            return True
    return False


def settle(rows: list[dict[str, Any]], text: str) -> tuple[list[dict[str, Any]], list[str]]:
    stated = named_with_dates(text)
    words = set(_key(flat(text)))
    out: list[dict[str, Any]] = []
    dates = repeats = 0
    for row in rows:
        if row.get("dob_iso") and _misspelt_twin(row, rows, words):
            repeats += 1
            continue
        found = {dob for name, dob in stated if _same(row.get("child_name"), name)}
        if len(found) == 1 and (dob := next(iter(found))) != str(row.get("dob_iso") or ""):
            dates += bool(row.get("dob_iso"))
            row = {**row, "dob_iso": dob}
        out.append(row)
    notes = []
    if dates:
        notes.append(f"{dates} child's date of birth differs from the signed statement" if dates == 1 else f"{dates} children's dates of birth differ from the signed statement")
        notes[-1] += ": the papers use the statement's. Check the record."
    if repeats:
        notes.append("The record has one child twice under two spellings: the papers name the child once, as the signed statement does. Check the record.")
    return (out if notes or out != rows else rows), notes


def respondents_own(text: str, names: Sequence[str]) -> set[str] | None:
    whole = flat(text)
    found = _WITH_RESPONDENT_RE.search(whole)
    if not found:
        return None
    count = _NUMBERS.get(found.group("n").lower()) or int(found.group("n"))
    if not 0 < count < len(names):
        return None
    after = whole[found.end() : found.end() + 900]
    cut = _NEXT_CHILDREN_RE.search(after)
    after = after[: cut.start()] if cut else after
    placed = []
    for name in names:
        first = (_key(name) or [""])[0]
        at = re.search(rf"(?i)\b{re.escape(first)}\b", after) if first else None
        if at:
            placed.append((at.start(), name))
    own = [name for _at, name in sorted(placed)]
    return set(own) if len(own) == count else set()
