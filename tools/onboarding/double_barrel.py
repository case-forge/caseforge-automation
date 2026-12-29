
from __future__ import annotations

import re


def _key(word: str) -> str:
    return re.sub(r"[-'\u2019.]", "", word).casefold()


def apply_double_barrel(client_name: str, respondent_name: str) -> str:
    try:
        if not isinstance(client_name, str) or not isinstance(respondent_name, str):
            return client_name
        respondent_words = respondent_name.split()
        if not respondent_words:
            return client_name
        surname_key = _key(respondent_words[-1])
        tokens = client_name.split()
        if not surname_key or len(tokens) < 3:
            return client_name
        prev, last = tokens[-2], tokens[-1]
        if "-" in prev or "-" in last:
            return client_name
        if surname_key not in (_key(prev), _key(last)):
            return client_name
        return " ".join([*tokens[:-2], f"{prev}-{last}"])
    except Exception:
        return client_name
