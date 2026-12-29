from __future__ import annotations

import re
import unicodedata

_BRACKETED = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_POSSESSIVE = re.compile(r"(?<=\w)['’]s\b")
_WORD = re.compile(r"[0-9a-z]+(?:['’-][0-9a-z]+)*")


def name_words(text: object) -> frozenset[str]:
    folded = unicodedata.normalize("NFKD", str(text or ""))
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch)).casefold()
    folded = _POSSESSIVE.sub("", _BRACKETED.sub(" ", folded))
    return frozenset(w.replace("’", "'") for w in _WORD.findall(folded))


def carries_name(name: object, query: object) -> bool:
    wanted = name_words(query)
    return bool(wanted) and wanted <= name_words(name)


_FOLDER_WORD = re.compile(r"[0-9a-z]+")


def _folder_tokens(text: object) -> list[str]:
    folded = unicodedata.normalize("NFKD", str(text or ""))
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch)).casefold()
    return _FOLDER_WORD.findall(_POSSESSIVE.sub("", _BRACKETED.sub(" ", folded)))


def folder_carries_name(folder_name: object, name: object) -> bool:
    want = _folder_tokens(name)
    have = _folder_tokens(folder_name)
    if len(want) < 2 or not have or have[0] != want[0]:
        return False
    return set(want) <= set(have[: len(want) + 2])


def any_carries_name(names: object, query: object) -> bool:
    return any(carries_name(n, query) for n in (names or ()))
