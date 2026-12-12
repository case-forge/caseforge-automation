from __future__ import annotations

import re

SURNAME_PARTICLES = frozenset({"de", "del", "della", "di", "da", "dos", "das", "du", "la", "le", "van", "von", "der", "den", "ter", "bin", "ibn", "al", "el", "st", "st."})
TITLES = frozenset({"mr", "mrs", "ms", "miss", "mx", "dr", "mr.", "mrs.", "ms.", "dr."})


def first_and_last(full_name: str) -> tuple[str, str]:
    words = re.sub(r"\s+", " ", str(full_name or "")).strip().split(" ")
    words = [w for w in words if w]
    while len(words) > 1 and words[0].lower() in TITLES:
        words = words[1:]
    if not words:
        return "", ""
    if len(words) == 1:
        return words[0], ""
    start = len(words) - 1
    while start > 1 and words[start - 1].lower() in SURNAME_PARTICLES:
        start -= 1
    return words[0], " ".join(words[start:])
