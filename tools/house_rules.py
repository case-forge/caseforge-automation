from __future__ import annotations

import json
from pathlib import Path
from typing import Any

RULES_PATH = Path(__file__).resolve().parent.parent / "runtime-data" / "house-rules.json"
_FALLBACK = {
    "attendance_note": {"title_max_words": 6, "default_minutes": 24},
    "final_hearing_bundle": {"copies": 2, "days_before_hearing": 5},
}


def rules() -> dict[str, Any]:
    try:
        data = json.loads(RULES_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _FALLBACK
    return data if isinstance(data, dict) else _FALLBACK


_CHOICES = {
    ("attendance_note", "title_max_words"): ("documents", "note_title_max_words"),
    ("attendance_note", "default_minutes"): ("billing", "standard_note_minutes"),
    ("final_hearing_bundle", "copies"): ("documents", "final_hearing_bundle_copies"),
    ("final_hearing_bundle", "days_before_hearing"): ("documents", "final_hearing_bundle_days_before"),
}


def _int(section: str, key: str) -> int:
    import firm_profile

    chosen = firm_profile.choice(*_CHOICES[section, key], None)
    if chosen is not None:
        return int(chosen)
    try:
        value = int(rules()[section][key])
    except (KeyError, TypeError, ValueError):
        value = int(_FALLBACK[section][key])
    return value if value > 0 else int(_FALLBACK[section][key])


def attendance_note_title_max_words() -> int:
    return _int("attendance_note", "title_max_words")


def attendance_note_default_minutes() -> int:
    return _int("attendance_note", "default_minutes")


def attendance_note_default_time() -> str:
    return f"{attendance_note_default_minutes()} mins"


def final_hearing_bundle_copies() -> int:
    return _int("final_hearing_bundle", "copies")


def final_hearing_bundle_days_before() -> int:
    return _int("final_hearing_bundle", "days_before_hearing")
