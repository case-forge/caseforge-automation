from __future__ import annotations

from collections.abc import Iterable

MAX_NAME_SUFFIX = 99


def numbered(name: str, number: int) -> str:
    if number <= 1:
        return name
    stem, dot, ext = name.rpartition(".")
    return f"{stem}-{number}.{ext}" if dot else f"{name}-{number}"


def free_name(name: str, taken: Iterable[str], *, start: int = 1) -> str:
    have = {str(t).casefold() for t in taken}
    for number in range(max(start, 1), MAX_NAME_SUFFIX + 1):
        candidate = numbered(name, number)
        if candidate.casefold() not in have:
            return candidate
    return ""
