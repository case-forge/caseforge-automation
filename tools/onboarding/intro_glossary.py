from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

PATH = Path(__file__).resolve().parents[2] / "runtime-data" / "intro-abbreviations.json"
CONTEXTS = ("heading", "label", "marker", "name-note", "term")
CONFIDENCES = ("seen", "to confirm")
PROMPT_LIMIT = 3000


@lru_cache(maxsize=4)
def _load(mtime_ns: int) -> tuple[dict[str, str], ...]:
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    rows = data.get("entries") if isinstance(data, dict) else None
    return tuple({k: str(v).strip() for k, v in row.items()} for row in rows or [] if isinstance(row, dict))


def entries() -> list[dict[str, str]]:
    try:
        stamp = PATH.stat().st_mtime_ns
    except OSError:
        stamp = 0
    return [dict(e) for e in _load(stamp)]


def abbreviations(context: str) -> tuple[str, ...]:
    return tuple(e["abbr"] for e in entries() if e.get("context") == context and e.get("abbr"))


def problems(entry: dict[str, Any]) -> list[str]:
    out = []
    for key in ("abbr", "meaning", "context", "confidence"):
        if not str(entry.get(key) or "").strip():
            out.append(f"{key} is empty")
    if str(entry.get("context") or "") and entry["context"] not in CONTEXTS:
        out.append(f"context {entry['context']!r} is not one of {', '.join(CONTEXTS)}")
    if str(entry.get("confidence") or "") and entry["confidence"] not in CONFIDENCES:
        out.append(f"confidence {entry['confidence']!r} is not one of {', '.join(CONFIDENCES)}")
    abbr = str(entry.get("abbr") or "")
    if abbr and abbr != abbr.upper():
        out.append("abbr is not upper case")
    return out


def phrase_regex(abbrs: tuple[str, ...]) -> str:
    return "|".join(re.escape(a).replace(r"\ ", r"\s+") for a in sorted(abbrs, key=len, reverse=True))


def prompt_section() -> str:
    lines = []
    for context, heading in (("term", "Shorthand"), ("marker", "Markers meaning nothing is known or applicable (leave the field empty)"),
                             ("name-note", "After a name, these words start a note, not part of the name")):
        rows = [e for e in entries() if e.get("context") == context]
        if rows:
            lines.append(f"{heading}: " + "; ".join(f"{e['abbr']} = {e['meaning']}" for e in rows))
    return ("Referral shorthand (fixed glossary, not part of the referral):\n" + "\n".join(lines))[:PROMPT_LIMIT] if lines else ""
