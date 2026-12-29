#!/usr/bin/env python3
"Shared candidate-name extractor: a small model call (``ROLE_NAME_EXTRACTOR``) reads the text for meaning."
from __future__ import annotations

import json
import threading
import time

_CACHE_TTL_SECONDS = 120.0
_CACHE_MAX = 256
_cache: dict[str, tuple[float, list[str]]] = {}
_cache_lock = threading.Lock()

_PROMPT = (
    "Extract every person's name mentioned in the text below: a full name, or a first name or surname on its own. "
    "A single word that is plainly someone's name counts, even with no first name and even at the start of the "
    "sentence: \"Smith rang this morning\" names Smith; \"any update on Jones?\" names Jones. When first name and surname appear together, give them as ONE string "
    "(\"Jane Doe\", never \"Jane\" and \"Doe\" separately). "
    "Reply with ONLY a JSON array of strings, e.g. [\"Jane Doe\"], and nothing after it. "
    "If no person is named, reply with []. Do not include titles on their own, roles such as \"the judge\" or "
    "\"my client\", case references, matter numbers, organisations, or places. "
    "Give just the name, never the words around it.\n\n"
    "Text: "
)


def _ask_model(text: str) -> list[str] | None:
    "The model's names for ``text``, or None when the call or its answer failed."
    import model_backend

    try:
        raw = model_backend.run_text(model_backend.ROLE_NAME_EXTRACTOR, _PROMPT + text, timeout=8.0)
    except Exception:
        return None
    if not raw:
        return None
    start = raw.find("[")
    if start < 0:
        return None
    try:
        parsed, _end = json.JSONDecoder().raw_decode(raw[start:])
    except (ValueError, TypeError):
        return None
    if not isinstance(parsed, list):
        return None
    names: list[str] = []
    seen: set[str] = set()
    for item in parsed:
        if not isinstance(item, str):
            continue
        name = item.strip()
        key = name.lower()
        if name and key not in seen:
            seen.add(key)
            names.append(name)
    return names


def extract_candidate_names_via_model(text: str) -> list[str]:
    "Person names in free text. Returns ``[]`` when none are named, and also when the model could not answer;"
    stripped = (text or "").strip()
    if not stripped:
        return []
    now = time.monotonic()
    with _cache_lock:
        entry = _cache.get(stripped)
        if entry and now < entry[0]:
            return list(entry[1])
    names = _ask_model(stripped)
    if names is None:
        return []
    with _cache_lock:
        if len(_cache) >= _CACHE_MAX:
            _cache.clear()
        _cache[stripped] = (now + _CACHE_TTL_SECONDS, list(names))
    return names


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extract", metavar="TEXT", help="Extract candidate names from one string and print them as JSON.")
    args = parser.parse_args()
    if args.extract is None:
        parser.print_help()
    else:
        print(json.dumps(extract_candidate_names_via_model(args.extract), ensure_ascii=False))
