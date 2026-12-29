
from __future__ import annotations

import re
from typing import Any, Mapping

_PASS_RE = re.compile(r"\b(?:dmarc|spf|dkim)\s*=\s*pass\b", re.IGNORECASE)
_DMARC_FAIL_RE = re.compile(r"\bdmarc\s*=\s*(?:fail|permerror)\b", re.IGNORECASE)


def authentication_results(message: Mapping[str, Any]) -> list[str]:
    rows = message.get("internetMessageHeaders")
    if not isinstance(rows, list):
        return []
    return [
        str(row.get("value") or "")
        for row in rows
        if isinstance(row, Mapping) and str(row.get("name") or "").strip().lower() == "authentication-results"
    ]


def sender_authenticated(message: Mapping[str, Any]) -> bool | None:
    results = authentication_results(message)
    if not results:
        return None
    text = " ".join(results)
    if _DMARC_FAIL_RE.search(text):
        return False
    return bool(_PASS_RE.search(text))


def sender_failed_authentication(message: Mapping[str, Any]) -> bool:
    return sender_authenticated(message) is False
