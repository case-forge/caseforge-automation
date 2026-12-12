
from __future__ import annotations

import re

_WINDOW = 2000

_WORD = r"[^\W\d_]+(?:[-'\u2019][^\W\d_]+)*"
_NOT_STOP = r"(?!(?:of|residing|address)\b)"
_NAME_WORD = _NOT_STOP + _WORD
_NAME = rf"({_NAME_WORD}(?:[ \t]+{_NAME_WORD}){{1,4}})"
_NO_MORE = rf"(?![^\W\d_\-'\u2019])(?![ \t]+{_NAME_WORD})"

_OPENING = re.compile(rf"\bI(?:[ \t]*,[ \t]*|[ \t]+){_NAME}[ \t]*,?[ \t]+of\b", re.IGNORECASE)
_TITLE = re.compile(
    r"\b(?:AFFIDAVIT|WITNESS[ \t]+STATEMENT|STATEMENT|STATUTORY[ \t]+DECLARATION)"
    rf"[ \t]+OF[ \t]+{_NAME}{_NO_MORE}",
    re.IGNORECASE,
)
_DEPONENT = re.compile(rf"\bDeponent[ \t]*:[ \t]*{_NAME}{_NO_MORE}", re.IGNORECASE)


def _key(name: str) -> str:
    return " ".join(name.casefold().split())


def deponent_name(text: str) -> str:
    if not text:
        return ""
    window = re.sub(r"[ \t]+", " ", text[:_WINDOW])
    found: list[tuple[int, str]] = []
    for pattern in (_OPENING, _TITLE, _DEPONENT):
        for match in pattern.finditer(window):
            found.append((match.start(1), match.group(1).strip()))
    if not found:
        return ""
    found.sort(key=lambda item: item[0])
    if len({_key(name) for _, name in found}) > 1:
        return ""
    return found[0][1]


def _words(value: str) -> list[str]:
    return re.findall(r"[^\W\d_]+", value.casefold())


def match_clients(name: str, clients: list[str]) -> list[str]:
    present = set(_words(name))
    matches = []
    for client in clients:
        words = _words(client)
        if words and all(word in present for word in words):
            matches.append(client)
    return matches
